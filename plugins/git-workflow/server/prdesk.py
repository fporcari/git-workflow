"""Review desk — local dashboard server for the git-workflow plugin.

Zero dependencies beyond the Python standard library and the provider's own
CLI/API (gh for GitHub, a token for Forgejo). Normal reads are local/provider
facts only. Explicit action buttons may start one ephemeral Codex or Claude
process; the Python server remains the sole writer of desk state.

Speed shape (the desk used to be slow for structural reasons, not slow code):

  * FETCH AND TRIAGE ARE SEPARATE. Boot and reload fetch provider facts and
    paint real rows. The explicit triage button runs on that downloaded JSON;
    each result is tied to a fingerprint, so a changed PR becomes stale rather
    than silently keeping yesterday's verdict.
  * ONE ROUND TRIP. `/api/desk` returns meta + queue + issues + state
    together, so first paint is a single request instead of four.
  * A SESSION CACHE, stale-while-revalidate (cache.py). Launching a desk
    clears it — starting the desk is a request for the truth now, not for
    yesterday's queue — and what it buys is everything that happens while
    the desk is up: a browser reload, the UI's polling, a second tab, the
    sibling desk on the same repo. The boot fetch is paid in the background
    before the browser is even open.
  * MERGE STATE IS PHASE TWO. It is the one expensive field; the table
    paints without it and fills in when it lands.
  * HTTP/1.1 keep-alive + ETags, so the UI's polling costs one 304.
  * THE TRIAGE IS COMPUTED AND PUBLISHED HERE. When the user presses
    pr-triage the desk computes the verdicts, the five blocks and the chase
    (verdicts.py, 0.07 ms for 52 PRs) and writes them to the state file
    itself. The model is asked only for what a field cannot answer, one PR at
    a time. Nothing of this runs at boot: a computed grid is not a triage
    until he asks for one.
  * THE MERGE GATE IS READ, not guessed (gate.py). Where a base restricts
    who may push, "approved + CLEAN + mine" is not the user's merge — the
    old field-only verdict said `A1 → merge it` there and was wrong.

    python3 prdesk.py [--repo owner/repo]... [--org [host/]owner]...
                      [--folder DIR] [--clones DIR]...
                      [--provider github|forgejo|fixture]
                      [--port N] [--me login] [--agent auto|codex|claude]

SCOPE (scope.py). With no flag the desk covers the cwd's repository, as it
always did; `--org` covers every repository of an owner with something open,
and a cwd that holds clones without being one covers that folder. Each member
keeps its own Desk — cache, state file, jobs, click ledger — and ScopeDesk
merges what they serve: every row carries `repo`, every POST names it.

Ports: without --port the desk takes its default (8399 pr, 8398 issue). When
that port already serves the SAME repo and desk the new process prints that
server's URL and exits instead of starting a twin; when it serves anything
else the OS picks a free port. The last line on stderr is always
`<kind> desk on http://127.0.0.1:<port>` with the port actually bound, so the
launcher opens what it reads there, never a number it assumed. A desk nobody
has used for two hours, with no job running, exits by itself: a poll marked
X-Git-Workflow-Background (the pane closed, the page hidden) is not a use.
"""

import argparse
import copy
import hashlib
import json
import os
import secrets
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen

import attribution
import cache
import deskstate
import gate as gatelib
import issuecheck
import jobs
import notify
import preparation
import scope as scopelib
import threads
import verdicts
import stances as stanceslib
from providers import PROVIDERS, get_provider
from verdicts import decorate, handoff, issue_handoff, issue_type

STATIC = Path(__file__).resolve().parent / "static"

# a batch is one digest line per item; the loop caps its parallel agents itself
MAX_BATCH = 20
# a review click is one gw call per row, no model: a whole Approvabili step
MAX_REVIEW = 50
REVIEW_EVENTS = {"approve": "approva", "changes": "chiedi modifiche", "skip": "salta"}


# the fields a verdict is a function of, and nothing else: hashing the whole
# row made a title edit or a body edit expire a triage that would not change
VERDICT_FIELDS = ("author", "labels", "draft", "base", "head", "merge",
                  "decision", "req", "reviews", "unresolved", "incomplete",
                  "assignees", "conflict_kind", "last")
GATE_FIELDS = ("branch", "protected", "can_land", "landers", "approvals",
               "codeowners_required", "owners", "per_path", "dismiss_stale",
               "conversation_resolution")


def triage_key(row, gate):
    """Fingerprint the provider facts THIS row's verdict reads."""
    payload = [[row.get(f) for f in VERDICT_FIELDS],
               [(gate or {}).get(f) for f in GATE_FIELDS]]
    return fingerprint(payload)


def fingerprint(payload):
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                     default=str).encode()
    return hashlib.sha256(raw).hexdigest()[:20]


def model_keys(row, gate=None, gate_known=True):
    """Independent validity keys for the three facts a model can add.

    A title edit does not stale a conflict reading, and a new review does not
    stale a one-line explanation. Keeping one fingerprint for all three was
    the source of both wasted reads and stale facts surviving where they
    mattered.
    """
    explained_issues = [
        {"issue": item.get("issue"), "title": item.get("title")}
        for item in row.get("closes") or []]
    problem_key = fingerprint([
        row.get("author"), row.get("head"), row.get("summary"),
        explained_issues])
    history_fields = ("labels", "draft", "base", "base_head", "head", "merge",
                      "decision", "req", "reviews", "unresolved", "incomplete",
                      "assignees", "last")
    history_key = (fingerprint(
        [[row.get(f) for f in history_fields],
         [(gate or {}).get(f) for f in GATE_FIELDS]])
        if gate_known else None)
    analysis_key = (fingerprint([problem_key, history_key])
                    if history_key else None)
    return {
        "what": fingerprint([row.get("title"), row.get("summary"),
                             explained_issues]),
        "problem": problem_key,
        "history": history_key,
        "analysis": analysis_key,
        "conflict": fingerprint([row.get("base"), row.get("base_head"),
                                 row.get("head"), row.get("merge")]),
    }


def row_number(row):
    """The PR number of a stored grid row, or None. The state file is written
    by a session that can die mid-write, so a malformed row costs that row and
    never the whole desk."""
    try:
        return int(row["n"])
    except (TypeError, ValueError, KeyError):
        return None


def triage_records(grid):
    """The published verdicts, by PR number."""
    return {row_number(row): row
            for block in (grid or {}).get("blocks", [])
            for row in block.get("rows", []) or []
            if row_number(row) is not None}


ADVICE_KEYS = ("stance", "why", "doubt", "lean", "hunk", "ask", "options",
               "draft", "checks")


def advice(note, keys):
    """The analysis' structured verdict, only while the analysis is current:
    a push or a new review voids it, as it voids an approval."""
    if (not note or not note.get("why") or not keys.get("analysis")
            or note.get("analysis_key") != keys["analysis"]):
        return None
    return {key: note.get(key) for key in ADVICE_KEYS}


def model_tasks(rows, notes, me):
    """The exact model-owned artifacts that are absent or out of date."""
    out = {}
    for row in rows:
        note = (notes or {}).get(str(row["n"])) or {}
        keys = row["model_keys"]
        tasks = []
        if row.get("author") == me and row.get("merge") == "DIRTY":
            if note.get("conflict_key") != keys["conflict"]:
                tasks.append("conflict")
        elif row.get("autorun") == "asks":
            if note.get("analysis_key") != keys["analysis"]:
                tasks.append("analysis")
        if tasks:
            out[str(row["n"])] = tasks
    return out


class Desk:
    """One repository's desk. `clone` False: `cwd` is not a checkout of it,
    so the desk reads and analyzes but never works in it."""

    def __init__(self, provider, repo, me, cwd, chat=False, kind="pr", agent="auto",
                 clone=True):
        self.provider = provider
        self.repo = repo
        self.me = me
        self.cwd = cwd
        self.clone = clone
        self.chat = chat
        self.kind = kind
        self.agent = agent
        self.write_token = secrets.token_urlsafe(32)
        self.timings = {}
        self._default = None

    @property
    def members(self):
        return [self]

    def member(self, repo=None):
        if repo is None or repo.lower() == self.repo.lower():
            return self
        raise KeyError("%s non è nello scope di questo desk" % repo)

    def member_info(self):
        return {"repo": self.repo, "provider": self.provider.name,
                "host": self.provider.host, "clone": self.clone,
                "cwd": self.cwd if self.clone else None}

    def scope_info(self):
        return {"name": self.repo, "members": [self.member_info()]}

    # ---- provider reads, all through the disk cache -------------------

    LOADERS = ("queue", "mergestates", "issues")

    def _timed(self, key, loader, refresh):
        t0 = time.time()
        data, age, source = cache.get(self.repo, key, loader, refresh)
        entry = {"ms": round((time.time() - t0) * 1000),
                 "age": round(age), "source": source,
                 "stamp": time.strftime("%Y-%m-%dT%H:%M:%S",
                                        time.localtime(time.time() - age))}
        # the priming pass pays the cost; the assembling read that follows is
        # a cache hit and must not overwrite what the round actually cost
        if entry["ms"] >= self.timings.get(key, {}).get("ms", -1):
            self.timings[key] = entry
        return data

    def _raw_queue(self, refresh=False):
        return self._timed("queue", lambda: self.provider.queue(self.repo, self.me), refresh)

    def _membership(self, refresh=False):
        return self._timed(
            "membership",
            lambda: self.provider.open_numbers(self.repo, self.me), refresh)

    def _mergestates(self, refresh=False):
        return self._timed("mergestates",
                           lambda: self.provider.mergestates(self.repo, self.me), refresh)

    def _raw_issues(self, refresh=False):
        return self._timed("issues", lambda: self.provider.issues(self.repo), refresh)

    def _gate(self, branch, refresh=False):
        """One base branch's gate, cached under its own key.

        Per branch, not per queue: the gate of a base is the same fact no
        matter which PRs happen to target it today, and keying it per branch
        is what lets the default branch be warm before the queue has even
        landed. A base whose gate is not in yet simply has no notes for a
        beat — the verdict falls back to its field-only reading and corrects
        itself, exactly as the merge state does."""
        return self._timed("gate:%s" % branch,
                           lambda: self.provider.gates(
                               self.repo, self.me, [branch]).get(branch), refresh)

    def _gates(self, bases, refresh=False):
        """Whatever is already known, warming the rest behind the caller."""
        gates = {}
        for branch in sorted({b for b in bases if b}):
            hit = cache.peek(self.repo, "gate:%s" % branch)
            if hit and not refresh:
                if hit[1]:
                    gates[branch] = hit[1]
                continue
            cache.warm(self.repo, "gate:%s" % branch,
                       lambda b=branch: self.provider.gates(
                           self.repo, self.me, [b]).get(b))
        return gates

    def _all_gates(self, bases, refresh=False):
        """Every base's gate, waited for — the triage export cannot leave one
        out. Concurrently: they are independent API reads."""
        bases = sorted({b for b in bases if b})
        if not bases:
            return {}
        with ThreadPoolExecutor(max_workers=min(len(bases), 8)) as pool:
            got = list(pool.map(lambda b: (b, self._gate(b, refresh)), bases))
        return {branch: gate for branch, gate in got if gate}

    def _relations(self, refresh=False):
        """Who commented where, every remote branch, and which PRs close
        which issues — none needs the queue, so all belong in the first
        wave."""
        return self._timed("relations", self._load_relations, refresh)

    def _load_relations(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            relations = pool.submit(self.provider.issue_relations, self.repo, self.me)
            branches = pool.submit(self.provider.remote_branches, self.cwd, self.repo)
            links = pool.submit(self.provider.pull_links, self.repo)
            try:
                links = links.result()
            except Exception as exc:
                # without them the desk is what it was before: the queue's PRs
                links = {"open": [], "merged": [], "error": str(exc)[:200]}
            default = self.default_branch()
            issuecheck.mark_released(self.cwd if self.clone else None, links, default)
            return {"relations": relations.result(), "branches": branches.result(),
                    "links": links, "default": default}

    def _crosscheck(self, queue_rows, refresh=False):
        got = self._relations(refresh)
        return issuecheck.collect(got["relations"], got["branches"], queue_rows,
                                  got.get("links"), got.get("default"))

    def prime(self, refresh=False):
        """Pay every cache miss CONCURRENTLY, in two waves.

        Assembling a snapshot reads five keys; done one after the other the
        cold misses add up to more than the old desk's parallel fetch. GitHub
        answers concurrent requests fine — it is only concurrency PER SEARCH
        QUERY that it throttles.

        Everything here is INDEPENDENT — nothing waits on the queue. Two
        serial waves would add up (measured: 4.9s + 5.2s = 10.2s), so the one
        thing that genuinely needs the queue, the gate of a base nobody has
        seen before, is left to fill in behind the paint like the merge state
        does. The default branch is primed here because it is almost always
        the only base that matters.
        """
        jobs = [lambda: self._raw_queue(refresh),
                lambda: self._membership(True),
                lambda: self._raw_issues(refresh),
                lambda: self._mergestates(refresh),
                lambda: self._relations(refresh),
                lambda: self._gate(self.default_branch(), refresh)]
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            for future in [pool.submit(job) for job in jobs]:
                try:
                    future.result()
                except Exception:
                    pass          # a gate or a cross-check that fails is a
                                  # missing annotation, never a blank desk

    def default_branch(self):
        if self._default is None:
            try:
                self._default = self.provider.default_branch(self.repo)
            except Exception:
                self._default = "main"
        return self._default

    def prefetch(self):
        """Warm every key behind the browser, at boot, in one background
        thread that runs the same two waves prime() does."""
        threading.Thread(target=self._prefetch_quietly, daemon=True).start()

    def _prefetch_quietly(self):
        try:
            self.prime()
        except Exception:
            pass

    # ---- assembled views ---------------------------------------------

    def _queue_facts(self, refresh=False, complete_gates=False, state=None):
        raw = self._raw_queue(refresh)
        membership = set(self._membership(refresh))
        known = {row["n"] for row in raw["rows"]}
        if membership - known:
            raw = self._raw_queue(True)
        rows = [dict(row) for row in raw["rows"]]
        rows = [row for row in rows if row["n"] in membership]
        raw = dict(raw, total=min(raw.get("total", len(rows)), len(membership)))
        states = self._mergestates(refresh) or {}
        notes = (state if state is not None else deskstate.load(self.repo))
        notes = notes.get("prs") or {}
        for row in rows:
            if row.get("merge") is None:
                row["merge"] = states.get(str(row["n"]))
            note = notes.get(str(row["n"])) or {}
            conflict_key = model_keys(row)["conflict"]
            row["conflict_kind"] = (
                note.get("conflict_kind")
                if note.get("conflict_key") == conflict_key else None)
            # the verification proof: the engine compares it with the head,
            # so a push past the tested SHA asks for the run again
            row["verified_sha"] = note.get("verified_sha")
        bases = sorted({row.get("base") for row in rows if row.get("base")})
        gates = (self._all_gates(bases, refresh) if complete_gates
                 else self._gates(bases, refresh)) or {}
        for row in rows:
            gate = gates.get(row.get("base"))
            row["gate"] = gatelib.notes(gate)
            row["triage_key"] = triage_key(row, gate)
            row["model_keys"] = model_keys(
                row, gate, complete_gates or row.get("base") in gates)
        return rows, raw, states, gates

    def _apply_triage(self, rows, grid, gates, notes=None):
        """Live verdicts on the rows a triage or an analyze has seen.

        The grid has been pure engine output since 0.17 — nothing in it is a
        model's to protect — so a published row whose provider facts moved is
        RE-VERDICTED here (decorate, 0.07 ms) instead of expiring. `stale` is
        gone as a state: what the fingerprint used to guard, the engine now
        recomputes on every read. `missing` is a row neither a triage press
        nor an analyze has ever seen, and is what the next press works: an
        analysis is strictly more than a triage cell, so the PR somebody
        flagged and the user analyzed directly does not come back as
        "senza verdetto", and keeps its cell when its facts move, exactly like a
        row the grid holds (analysis_stale marks the panel, not the cell).
        """
        records = triage_records(grid)
        analyzed = {int(n) for n, note in (notes or {}).items()
                    if (note or {}).get("analysis_key") and n.isdigit()}
        seen = (set(records) | analyzed |
                {row["n"] for row in rows if row.get("maintainer_review")})
        counts = {"current": 0, "missing": 0, "stale": 0}
        if seen:
            decorate(rows, self.me, gates)
        for row in rows:
            if row["n"] in seen:
                status = "current"
                row["action"] = handoff(
                    row, self.repo,
                    self.provider.merge_command(self.repo, row["n"]))
            else:
                status = "missing"
                row.update(state="untriaged", autorun="-", waiting_on=None,
                           action=None, todo="senza verdetto")
            row["triage_status"] = status
            counts[status] += 1
        return counts

    def _current_grid(self, grid, rows, state):
        """The published grid, rebuilt on the live verdicts, with the model's
        one-line `what` where it wrote one. Only the `generated` stamp is the
        press's own; the blocks follow the provider."""
        if not grid:
            return None
        current = [row for row in rows if row["triage_status"] == "current"]
        notes = state.get("prs") or {}
        visible = {"generated": grid.get("generated"),
                   "blocks": verdicts.blocks(current)}
        live = {row["n"]: row for row in current}
        for block in visible["blocks"]:
            for row in block["rows"]:
                note = notes.get(str(row["n"])) or {}
                current_key = live[row["n"]]["model_keys"]["what"]
                if note.get("what_key") == current_key:
                    row["what"] = note.get("what") or row.get("what")
        return visible

    def queue(self, refresh=False):
        state = deskstate.load(self.repo)
        rows, raw, states, gates = self._queue_facts(refresh, state=state)
        counts = self._apply_triage(rows, state.get("grid"), gates,
                                    state.get("prs"))
        deskstate.annotate_prs(rows, state)
        for row in rows:
            note = row.get("skill") or {}
            keys = row["model_keys"]
            row["analysis_stale"] = bool(
                note.get("analysis") and keys["analysis"] and
                note.get("analysis_key") != keys["analysis"])
            row["what_stale"] = bool(
                note.get("what") and note.get("what_key") != keys["what"])
            row["conflict_stale"] = bool(
                note.get("conflict_kind") and
                note.get("conflict_key") != keys["conflict"])
            row["advice"] = advice(note, keys)
        deskstate.annotate_requests(rows, state)
        orders = state.get("orders") or {}
        for row in rows:
            row["order"] = orders.get(str(row["n"]))
            row["repo"] = self.repo
        complete = counts["missing"] == 0
        triaged = [row for row in rows if row["triage_status"] == "current"]
        return {"rows": rows, "total": raw.get("total", len(rows)),
                "truncated": raw.get("truncated", False),
                "mergestate_pending": not states,
                "chase": verdicts.chase(triaged, self.me) if triaged else {},
                "replies": verdicts.replies(triaged, self.me),
                "session": state.get("session"),
                "gates": gates,
                "grid": self._current_grid(state.get("grid"), rows, state),
                "triage_complete": complete,
                "triage_counts": counts}

    def issues(self, refresh=False):
        raw = self._raw_issues(refresh)
        rows = [dict(row) for row in raw["rows"]]
        state = deskstate.load(self.repo)
        notes = state.get("issues") or {}
        for row in rows:
            record = notes.get(str(row["n"])) or {}
            # a reading of the body beats a guess from the labels, so the
            # model's type wins where it wrote one — and there is one type
            # per row, not one here and another in the analysis panel
            row["type"] = record.get("type") or issue_type(row["labels"],
                                                           row["title"])
            row["impact"] = record.get("impact")
            row["urgency"] = record.get("urgency")
            row["after"] = record.get("after") or []
            # an analysis is dated, and the issue's own last activity says
            # whether it has been overtaken. No fingerprint to copy: the
            # date is a fact the model already knows how to write.
            at = record.get("at")
            row["analysis_at"] = at
            row["analysis_stale"] = bool(
                at and not deskstate.issue_analysis_fresh(record, row.get("updated")))
            row["action"] = issue_handoff(row, self.repo)
            row["repo"] = self.repo
        deskstate.annotate_issues(rows, state)
        deskstate.annotate_requests(rows, state)
        try:
            check = self._crosscheck(self._raw_queue(False)["rows"], refresh)
            issuecheck.annotate(rows, check)
            shortlist = issuecheck.shortlist_export(rows)
        except Exception as exc:
            for row in rows:
                row.setdefault("cross", {"branches": [], "open_prs": row.get("prs") or [],
                                         "pending_release": [],
                                         "seen_by_me": None, "mine": None,
                                         "note": "cross-check non disponibile: %s"
                                                 % str(exc)[:80]})
            shortlist = None
        # the desk shows only what is still to take: an open PR citing the
        # issue already carries it, a fix merged on a base that is not the
        # default waits for the release that closes it, and somebody else's
        # assignment is theirs
        with_pr = [row for row in rows if row["cross"]["open_prs"]]
        pending = [row for row in rows if not row["cross"]["open_prs"]
                   and row["cross"].get("pending_release")]
        taken = [row for row in rows if not row["cross"]["open_prs"]
                 and not row["cross"].get("pending_release")
                 and row["assignees"] and self.me not in row["assignees"]]
        gone = {row["n"] for row in with_pr + pending + taken}
        rows = [row for row in rows if row["n"] not in gone]
        picked = {r["n"] for r in (shortlist or {}).get("rows", [])}
        for row in rows:
            row["in_shortlist"] = row["n"] in picked
        for row in with_pr:
            row["excluded"] = "with_pr"
        for row in pending:
            row["excluded"] = "pending_release"
        for row in taken:
            row["excluded"] = "taken"
        return {"rows": rows, "total": raw.get("total", len(rows)),
                "excluded_with_pr": len(with_pr),
                "excluded_pending_release": len(pending),
                "excluded_taken": len(taken),
                # out of the list, not out of the picture: the threads view
                # pairs every open issue with the PR that closes it
                "others": with_pr + pending + taken,
                "truncated": raw.get("truncated", False),
                "shortlist": shortlist,
                "ranked": bool(shortlist and any(r.get("impact")
                                                 for r in shortlist["rows"]))}

    def preparing(self):
        return {kind: preparation.running(self.repo, kind)
                for kind in preparation.KINDS}

    def stances(self, queue=None, issues=None):
        queue = queue or self.queue()
        issues = issues or self.issues()
        return stanceslib.build(queue, deskstate.load(self.repo), self.me,
                               jobs.active(self.repo), self.preparing(), issues)

    def todo(self):
        section = stanceslib.review_section(self.queue(), deskstate.load(self.repo), self.me)
        return {"rows": stanceslib.todo(section)}

    def rows_in_loops(self, but):
        """The rows of the open loops, clicked or one-shot, other than `but`:
        the same set pressed again is that loop's own request."""
        rows = {n for n, key in deskstate.held_rows(deskstate.load(self.repo)).items()
                if key != but}
        for job in jobs.active(self.repo):
            if "run:%s" % job.get("key") != but:
                rows.update(int(n) for n in (job.get("request") or {}).get("ns") or [])
        return rows

    def live_state(self):
        st = deskstate.load(self.repo)
        active_jobs = jobs.active(self.repo)
        ledger = st.get("requests") or {}
        flows = {key.split(":", 1)[1]: deskstate.effective(rec)
                 for key, rec in ledger.items()
                 if key.startswith(("triage:", "run:"))}
        grid = st.get("grid") or {}
        chat = deskstate.chat_attached(self.repo, st, self.kind)
        return {"feed": (st.get("feed") or [])[-50:], "flows": flows,
                "chat": {"attached": bool(chat),
                         "at": (chat or {}).get("at")},
                "runs": st.get("runs") or {},
                "prepare": {kind: stanceslib.prepare_info(st, kind, held)
                            for kind, held in self.preparing().items()},
                "working": deskstate.working(self.repo, st),
                "workings": deskstate.workings(self.repo, st),
                "provider_refresh": st.get("provider_refresh"),
                # the stamp, not the grid: the page reads the reconciled rows
                # from /api/queue rather than matching fingerprints a second
                # time in its own copy of the rule
                "triage": {"generated": grid.get("generated")},
                "chase": st.get("chase") or {},
                "session": st.get("session"), "pong": st.get("pong"),
                "agent": {"mode": "on-demand", "selected": self.agent,
                          "busy": bool(active_jobs), "jobs": active_jobs}}

    def snapshot(self, refresh=False):
        """Everything the UI needs, in one response."""
        self.timings = {}
        self.prime(refresh)
        # prime() already paid the refresh; these two read the warm cache
        queue = self.queue()
        issues = self.issues(refresh)
        every_issue = issues["rows"] + issues["others"]
        threads.link_closes(queue["rows"], every_issue)
        return {"meta": {"repo": self.repo, "me": self.me,
                         "provider": self.provider.name,
                         "chat": False, "detached": True, "desk": self.kind,
                         "write_token": self.write_token,
                         "scope": self.scope_info()},
                "queue": queue, "issues": issues,
                "threads": threads.build(queue["rows"], every_issue, self.me),
                "stances": self.stances(queue, issues),
                "state": self.live_state(),
                "timings": dict(self.timings),
                "generated": time.strftime("%H:%M:%S")}

    def prepare_async(self, kinds=preparation.KINDS):
        """The preparation, behind the caller: the lock keeps a second
        press, or a run still going from last night, from doubling it."""
        threading.Thread(target=preparation.prepare_all,
                         args=(self.members, kinds), daemon=True).start()

    def run_triage(self, flow=None, fresh=True):
        """The explicit triage run, in full: compute the verdicts, PUBLISH the
        keyed grid and the chase blocks, and write the rows file the skill
        reads.

        The grid is deterministic (verdicts.py, 0.07 ms for 52 PRs) and the
        desk owns it end to end. Handing it to a model to copy back verbatim
        cost a turn and lost a row whenever the copy slipped; what a model
        adds is written per PR, in `prs.<n>` — the one-line `what`, the
        analysis, and `conflict_kind`, the single fact the engine cannot read
        off a field. Publishing stays explicit: nothing here runs at boot.

        The press pays a FRESH provider read: publishing on a
        stale-while-revalidate snapshot meant the refresh it triggered landed
        seconds later and contradicted the grid it had just published. And it
        is incremental for the model: `model_tasks` names the exact stale
        artifacts, so an unrelated title edit never re-buys an analysis and
        a same-day push never preserves one.
        """
        state = deskstate.load(self.repo)
        rows, _, _, gates = self._queue_facts(refresh=fresh,
                                              complete_gates=True, state=state)
        decorate(rows, self.me, gates)
        for row in rows:
            row["action"] = handoff(
                row, self.repo,
                self.provider.merge_command(self.repo, row["n"]))
        grid = {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "blocks": verdicts.blocks(rows)}
        chase = verdicts.chase(rows, self.me)

        flow = flow or ("pr-triage" if self.kind == "pr" else "issue-triage")
        if flow == "pr-triage":     # ordering the shortlist must not publish
            def publish(state):     # a PR grid nobody ran
                state["grid"] = grid
                state["chase"] = chase
            deskstate.update(self.repo, publish)

        issues = self.issues(refresh=fresh and flow == "issue-triage")
        tasks = model_tasks(rows, state.get("prs"), self.me)
        payload = {"repo": self.repo, "me": self.me,
                   "generated": grid["generated"],
                   "queue": rows, "issues": issues["rows"],
                   "grid": grid, "chase": chase, "gates": gates,
                   "model_tasks": tasks,
                   "needs_model": [int(n) for n in tasks],
                   # the numbers only: every one of them is already a full row
                   # under "issues", and repeating them doubled the payload
                   "shortlist": [r["n"] for r in (issues["shortlist"] or {}).get("rows", [])]}
        path = deskstate.runtime_path(self.repo, "%s-rows.json" % flow)
        path.write_text(json.dumps(payload, indent=1))
        return path

    def review_targets(self):
        """{n: card} of the PRs whose review is asked of the user now, in any
        step of Da rivedere: the only rows a review click may name."""
        section = stanceslib.review_section(self.queue(), deskstate.load(self.repo),
                                           self.me)
        cards = ([card for step in section["steps"] for card in step["rows"]]
                 + section["skipped"])
        return {card["n"]: card for card in cards}

    def close_targets(self):
        """{n: card} of the issues the analysis found already fixed: the only
        ones a closing click may name."""
        section = stanceslib.issue_section(self.issues(), deskstate.load(self.repo))
        return {card["n"]: card for card in section["steps"][0]["rows"]}

    def analysis_inputs(self, n):
        """The keys and the compact evidence a pr-analyze job of PR `n`
        receives. It READS THE PROVIDER, so callers run it inside the job."""
        row = next((row for row in self.queue()["rows"]
                    if row["n"] == n), None)
        if not row:
            return {}, {"probe": None}
        keys = row.get("model_keys") or {}
        if keys.get("analysis") is None:
            rows, _, _, gates = self._queue_facts(complete_gates=True)
            decorate(rows, self.me, gates)
            row = next((item for item in rows if item["n"] == n), row)
            keys = row.get("model_keys") or {}
        try:
            probe = self.provider.analysis_probe(self.repo, n)
        except Exception as exc:
            probe = {"fresh": False, "error": str(exc)[:160]}
        if (probe and probe.get("fresh") and probe.get("head")
                and probe["head"] != row.get("head")):
            rows, _, _, gates = self._queue_facts(
                refresh=True, complete_gates=True)
            decorate(rows, self.me, gates)
            row = next((item for item in rows if item["n"] == n), row)
            keys = row.get("model_keys") or {}
        note = ((deskstate.load(self.repo).get("prs") or {})
                .get(str(n)) or {})
        cached_problem = (note.get("problem")
                          if note.get("problem_key") == keys.get("problem")
                          else None)
        keys = dict(keys, problem_head=row.get("head"))
        if probe and probe.get("fresh") and probe.get("head"):
            # the tests as they stood on the head this analysis reads: the
            # approvable filter's gate, decided here and never by the model
            keys["checks"] = {"head": probe["head"],
                              "state": (probe.get("checks") or {}).get("state")}
        giant = None
        if verdicts.too_big(row):
            try:
                giant = verdicts.giant_plan(self.provider.pr_files(self.repo, n))
            except Exception as exc:
                giant = {"error": str(exc)[:160], "budget": verdicts.GIANT_BUDGET}
        context = {
            "row": {key: row.get(key) for key in (
                "n", "title", "summary", "author", "created", "base",
                "base_head", "head", "merge", "decision", "req", "reviews",
                "unresolved", "threads", "closes", "last")},
            "probe": probe,
            "cached_problem": cached_problem,
            "previous_problem": note.get("problem"),
            "previous_problem_head": note.get("problem_head"),
        }
        if giant:
            context["giant"] = giant
        return keys, context


def repo_labels(repos):
    """The short name of each repository on a desk that covers several:
    the owner goes when they share it, and so does a common name prefix
    (erpy/erpy-engine, erpy/erpy-ext → engine, ext)."""
    names = [r.split("/")[1] if len({x.split("/")[0].lower() for x in repos}) == 1 else r
             for r in repos]
    prefix = names[0] if names else ""
    for name in names[1:]:
        while prefix and not name.startswith(prefix):
            prefix = prefix[:-1]
    cut = prefix.rfind("-") + 1 if len(names) > 1 and "-" in prefix else 0
    return {repo: (name[cut:] or name) for repo, name in zip(repos, names)}


class ScopeDesk:
    """Several repositories behind one desk. Each keeps its own Desk — its
    own cache, state file, jobs and chat ledger, exactly as if it had a desk
    of its own — and this merges what they serve: every row says its `repo`,
    and every action goes to the member it names."""

    def __init__(self, name, desks, me, kind="pr", agent="auto"):
        self.repo = name
        self.desks = list(desks)
        self.me = me
        self.kind = kind
        self.agent = agent
        self.chat = False
        self.provider = self.desks[0].provider
        self.write_token = secrets.token_urlsafe(32)
        self.timings = {}
        self.labels = repo_labels([d.repo for d in self.desks])

    @property
    def members(self):
        return list(self.desks)

    def member(self, repo=None):
        if repo is None:
            raise KeyError("questo desk copre %d repo: serve `repo`" % len(self.desks))
        for desk in self.desks:
            if desk.repo.lower() == repo.lower():
                return desk
        raise KeyError("%s non è nello scope %s" % (repo, self.repo))

    def scope_info(self):
        return {"name": self.repo,
                "members": [dict(d.member_info(), label=self.labels[d.repo])
                            for d in self.desks]}

    def _each(self, work):
        with ThreadPoolExecutor(max_workers=min(len(self.desks), 8)) as pool:
            return list(pool.map(work, self.desks))

    def _label(self, rows):
        for row in rows:
            row["label"] = "%s #%s" % (self.labels[row["repo"]], row["n"])
        return rows

    def prime(self, refresh=False):
        self._each(lambda d: d.prime(refresh))

    def prefetch(self):
        threading.Thread(target=self._prefetch_quietly, daemon=True).start()

    def _prefetch_quietly(self):
        try:
            self.prime()
        except Exception:
            pass

    def queue(self, refresh=False):
        parts = self._each(lambda d: d.queue(refresh))
        rows = self._label([row for part in parts for row in part["rows"]])
        rows.sort(key=lambda r: r.get("created") or "", reverse=True)
        triaged = [row for row in rows if row["triage_status"] == "current"]
        grids = [part["grid"] for part in parts if part.get("grid")]
        grid = None
        if grids:
            blocks = [{"title": block["title"], "rows": []} for block in grids[0]["blocks"]]
            for g in grids:
                for merged, block in zip(blocks, g["blocks"]):
                    merged["rows"] += block["rows"]
            grid = {"generated": max(g.get("generated") or "" for g in grids),
                    "blocks": blocks}
        counts = {key: sum(part["triage_counts"][key] for part in parts)
                  for key in ("current", "missing", "stale")}
        return {"rows": rows,
                "total": sum(part["total"] for part in parts),
                "truncated": any(part["truncated"] for part in parts),
                "mergestate_pending": any(part["mergestate_pending"] for part in parts),
                "chase": verdicts.chase(triaged, self.me) if triaged else {},
                "replies": verdicts.replies(triaged, self.me),
                "session": next((p["session"] for p in parts if p.get("session")), None),
                "gates": {},
                "grid": grid,
                "triage_complete": all(part["triage_complete"] for part in parts),
                "triage_counts": counts}

    def issues(self, refresh=False):
        parts = self._each(lambda d: d.issues(refresh))
        rows = self._label([row for part in parts for row in part["rows"]])
        others = self._label([row for part in parts for row in part["others"]])
        rows.sort(key=lambda r: r.get("created") or "", reverse=True)
        cited = self._cited_across(rows)
        moved = [row for row in rows if (row["repo"].lower(), row["n"]) in cited]
        for row in moved:
            prs = cited[(row["repo"].lower(), row["n"])]
            row["excluded"] = "with_pr"
            row["in_shortlist"] = False
            row["cross"] = dict(row.get("cross") or {}, open_prs_elsewhere=prs,
                                note="PR aperta: %s" % " ".join(prs))
        rows = [row for row in rows if row not in moved]
        others = others + moved
        shortlists = [part["shortlist"] for part in parts if part.get("shortlist")]
        shortlist = None
        if shortlists:
            gone = {(row["repo"], row["n"]) for row in moved}
            picked = [row for s in shortlists for row in s["rows"]
                      if (row["repo"], row["n"]) not in gone]
            for row in picked:
                row["label"] = "%s #%s" % (self.labels[row["repo"]], row["n"])
            shortlist = {"computed": True, "rows": picked}
        return {"rows": rows, "others": others,
                "total": sum(part["total"] for part in parts),
                "excluded_with_pr": sum(part["excluded_with_pr"] for part in parts) + len(moved),
                "excluded_pending_release": sum(part.get("excluded_pending_release", 0)
                                                for part in parts),
                "excluded_taken": sum(part["excluded_taken"] for part in parts),
                "truncated": any(part["truncated"] for part in parts),
                "shortlist": shortlist,
                "ranked": any(part["ranked"] for part in parts)}

    def _cited_across(self, issue_rows):
        """{(repo, n): [label]} of the issues an open PR of ANOTHER member
        closes or cites: each member's cross-check sees only its own PRs."""
        by_lower = {d.repo.lower(): d.repo for d in self.desks}
        cited = {}
        for desk in self.desks:
            try:
                every_open = desk._relations(False).get("links", {}).get("open") or []
            except Exception:
                every_open = []
            for row in desk._raw_queue(False)["rows"] + every_open:
                for item in row.get("closes") or []:
                    if (item.get("repo") or "").lower() in by_lower:
                        label = "%s #%s" % (self.labels[desk.repo], row["n"])
                        found = cited.setdefault((item["repo"].lower(), item["issue"]), [])
                        if label not in found:
                            found.append(label)
        for row in issue_rows:
            for item in row.get("prs_elsewhere") or []:
                other = by_lower.get(item["repo"].lower())
                if other:
                    label = "%s #%s" % (self.labels[other], item["n"])
                    found = cited.setdefault((row["repo"].lower(), row["n"]), [])
                    if label not in found:
                        found.append(label)
        return cited

    def stances(self):
        return stanceslib.merge(self._each(lambda d: d.stances()))

    def todo(self):
        return {"rows": [row for part in self._each(lambda d: d.todo()) for row in part["rows"]]}

    def prepare_async(self, kinds=preparation.KINDS):
        threading.Thread(target=preparation.prepare_all,
                         args=(self.members, kinds), daemon=True).start()

    def live_state(self):
        parts = [(d.repo, d.live_state()) for d in self.desks]
        feed = [dict(line, repo=repo) for repo, st in parts for line in st["feed"]]
        feed.sort(key=lambda line: line.get("at") or "")
        workings = [dict(mark, repo=repo) for repo, st in parts for mark in st["workings"]]
        refreshes = [st["provider_refresh"] for _, st in parts if st["provider_refresh"]]
        stamps = [st["triage"]["generated"] for _, st in parts if st["triage"]["generated"]]
        chats = [st["chat"] for _, st in parts if st["chat"]["attached"]]
        jobs_now = [job for _, st in parts for job in st["agent"]["jobs"]]
        merged = {}
        for key in ("flows", "runs", "chase"):
            merged[key] = {}
            for _, st in parts:
                merged[key].update(st[key])
        return {"feed": feed[-50:], "flows": merged["flows"],
                "chat": {"attached": bool(chats), "at": chats[0]["at"] if chats else None},
                "runs": merged["runs"],
                "prepare": parts[0][1]["prepare"] if len(parts) == 1 else
                {kind: next((st["prepare"][kind] for _, st in parts
                             if st["prepare"][kind]["status"] == "running"),
                            parts[0][1]["prepare"][kind]) for kind in preparation.KINDS},
                "working": workings[0] if workings else None,
                "workings": workings,
                "provider_refresh": max(refreshes, key=lambda r: r.get("token") or "")
                if refreshes else None,
                "triage": {"generated": max(stamps) if stamps else None},
                "chase": merged["chase"],
                "session": next((st["session"] for _, st in parts if st["session"]), None),
                "pong": next((st["pong"] for _, st in parts if st["pong"]), None),
                "agent": {"mode": "on-demand", "selected": self.agent,
                          "busy": bool(jobs_now), "jobs": jobs_now}}

    def snapshot(self, refresh=False):
        for desk in self.desks:
            desk.timings = {}
        self.prime(refresh)
        queue = self.queue()
        issues = self.issues(refresh)
        every_issue = issues["rows"] + issues["others"]
        threads.link_closes(queue["rows"], every_issue)
        self.timings = {}
        for desk in self.desks:
            for key, entry in desk.timings.items():
                if entry["ms"] >= self.timings.get(key, {}).get("ms", -1):
                    self.timings[key] = entry
        return {"meta": {"repo": self.repo, "me": self.me,
                         "provider": self.provider.name,
                         "chat": False, "detached": True, "desk": self.kind,
                         "write_token": self.write_token,
                         "scope": self.scope_info()},
                "queue": queue, "issues": issues,
                "threads": threads.build(queue["rows"], every_issue, self.me),
                "stances": self.stances(),
                "state": self.live_state(),
                "timings": dict(self.timings),
                "generated": time.strftime("%H:%M:%S")}


DEFAULT_PORTS = {"pr": 8399, "issue": 8398}
IDLE_EXIT = 7200
# a poll nobody is looking at: the pane closed, the page hidden
BACKGROUND = "X-Git-Workflow-Background"
REFRESH_AFTER = 1800
WATCHING = 120


def stop_server(server):
    jobs.shutdown()
    server.shutdown()


def running_desk(port):
    try:
        with urlopen("http://127.0.0.1:%s/api/meta" % port, timeout=1) as resp:
            return json.load(resp)
    except (OSError, ValueError):
        return None


def open_server(kind, repo, wanted=0, handler=None):
    """Returns (server, None) with a bound socket, or (None, url) when the
    default port already serves this very desk and the caller should open
    that URL instead. An explicit port is the caller's word: strict."""
    handler = handler or Handler
    if wanted:
        return ThreadingHTTPServer(("127.0.0.1", wanted), handler), None
    default = DEFAULT_PORTS[kind]
    try:
        return ThreadingHTTPServer(("127.0.0.1", default), handler), None
    except OSError:
        pass
    meta = running_desk(default)
    if meta and meta.get("repo") == repo and meta.get("desk") == kind:
        return None, "http://127.0.0.1:%s" % default
    return ThreadingHTTPServer(("127.0.0.1", 0), handler), None


def idle_expired(last_request, now, limit, active_jobs):
    return bool(limit) and now - last_request >= limit and not active_jobs


def refresh_due(read_at, last_request, now, limit, watching=WATCHING):
    """Somebody is looking at the desk and what it shows was read `limit` ago."""
    return bool(limit) and now - last_request < watching and now - read_at >= limit


class Handler(BaseHTTPRequestHandler):
    desk = None
    prepare_on_fetch = False
    protocol_version = "HTTP/1.1"      # keep-alive: the UI polls every few seconds
    last_request = time.monotonic()
    read_at = time.monotonic()

    def log_message(self, fmt, *args):
        pass

    def parse_request(self):
        parsed = super().parse_request()
        if parsed and self.headers.get(BACKGROUND) != "1":
            Handler.last_request = time.monotonic()
        return parsed

    def _send(self, code, body, ctype="application/json; charset=utf-8", etag=None):
        payload = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if etag:
            self.send_header("ETag", etag)
        self.end_headers()
        self.wfile.write(payload)

    VOLATILE = ("generated", "timings")

    def _valid_host(self):
        port = self.server.server_address[1]
        return self.headers.get("Host", "").lower() in (
            "127.0.0.1:%s" % port, "localhost:%s" % port)

    def _send_tagged(self, body):
        """304 when the caller already has this payload — the UI polls a few
        times a minute and most polls change nothing. Anything that moves on
        every request is stripped from the tag first, or it would never
        match: the clock and timings."""
        payload = json.dumps(body).encode()
        stable = copy.deepcopy({k: v for k, v in body.items()
                                if k not in self.VOLATILE})
        etag = '"%s"' % hashlib.sha1(json.dumps(stable, sort_keys=True, default=str
                                                ).encode()).hexdigest()[:16]
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send(200, payload, etag=etag)

    def do_GET(self):
        if not self._valid_host():
            self._send(403, {"error": "invalid Host header"})
            return
        url = urlparse(self.path)
        refresh = "refresh" in parse_qs(url.query)
        try:
            if url.path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(),
                           "text/html; charset=utf-8")
            elif url.path == "/api/desk":
                self._send_tagged(self.desk.snapshot(refresh))
            elif url.path == "/api/meta":
                self._send(200, {"repo": self.desk.repo, "me": self.desk.me,
                                 "provider": self.desk.provider.name,
                                 "chat": self.desk.chat, "desk": self.desk.kind,
                                 "write_token": self.desk.write_token,
                                 "scope": self.desk.scope_info(),
                                 "generated": time.strftime("%H:%M:%S")})
            elif url.path == "/api/queue":
                self._send_tagged(dict(self.desk.queue(refresh),
                                       generated=time.strftime("%H:%M:%S")))
            elif url.path == "/api/issues":
                self._send_tagged(dict(self.desk.issues(refresh),
                                       generated=time.strftime("%H:%M:%S")))
            elif url.path == "/api/todo":
                self._send_tagged(self.desk.todo())
            elif url.path == "/api/feed":
                self._send(200, {"feed": self.desk.live_state()["feed"]})
            elif url.path == "/api/state":
                self._send_tagged(self.desk.live_state())
            elif url.path == "/api/selftest":
                self._send(200, self._selftest())
            elif url.path.startswith("/api/job/"):
                job_id = url.path.rsplit("/", 1)[1]
                job = next((found for found in (jobs.get(d.repo, job_id)
                                                for d in self.desk.members) if found), None)
                self._send(200 if job else 404, job or {"error": "unknown job"})
            else:
                self._send(404, {"error": "not found"})
        except Exception as exc:
            self._send(502, {"error": str(exc)})

    def _selftest(self):
        out = {}
        try:
            out["provider"] = {"ok": True, "login": self.desk.provider.whoami()}
        except Exception as exc:
            out["provider"] = {"ok": False, "error": str(exc)[:200]}
        first = self.desk.members[0]
        try:
            for desk in self.desk.members:
                deskstate.update(desk.repo, lambda state: None)
            out["state_file"] = {"ok": True,
                                 "path": str(deskstate.state_path(first.repo))}
        except Exception as exc:
            out["state_file"] = {"ok": False, "error": str(exc)[:200]}
        hit = cache.peek(first.repo, "queue")
        out["cache"] = {"ok": bool(hit), "age": round(hit[0]) if hit else None,
                        "path": str(cache.cache_path(first.repo))}
        try:
            out["agent"] = {"ok": True,
                            "selected": jobs.resolve_agent(self.desk.agent),
                            "mode": "on-demand"}
        except Exception as exc:
            out["agent"] = {"ok": False, "error": str(exc)[:200],
                            "mode": "on-demand"}
        return out

    def do_POST(self):
        if not self._valid_host():
            self._send(403, {"error": "invalid Host header"})
            return
        url = urlparse(self.path)
        try:
            if self.headers.get("X-Git-Workflow-Token") != self.desk.write_token:
                self._send(403, {"error": "invalid write token"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length > 65536:
                self._send(413, {"error": "request body too large"})
                return
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
            if not isinstance(body, dict):
                self._send(400, {"error": "JSON object required"})
                return
            parts = url.path.strip("/").split("/")
            item = len(parts) == 4 and parts[0] == "api" and parts[1] in ("pr", "issue")
            desk = None
            if item:
                try:
                    desk = self.desk.member(body.get("repo"))
                except KeyError as exc:
                    self._send(400, {"error": str(exc)})
                    return
            if item and parts[1] == "pr" and parts[3] == "analyze":
                self._analyze_pr(desk, int(parts[2]))
            elif item and parts[1] == "pr" and parts[3] == "explain":
                # the one line the factual row cannot write: what this PR is
                # FOR, in the user's language. One row, one sentence — instead
                # of the whole queue's titles rewritten every refresh.
                n = int(parts[2])
                what_key = self._model_key(desk, n, "what")
                response = self._chat_handoff(desk, "explain", n, {"what_key": what_key},
                                              "spiegazione #%s" % n)
                if response is None:
                    response = {"job": jobs.explain_pr(
                        desk.repo, n, desk.me, desk.cwd, desk.agent, what_key)}
                self._send(202, response)
            elif item and parts[1] == "pr" and parts[3] == "order":
                if not self._can_work(desk):
                    return
                n = int(parts[2])
                order = deskstate.add_order(desk.repo, n, body.get("propose", ""),
                                            body.get("draft"), body.get("instruction", ""))
                response = self._chat_handoff(desk, "order", n, {"flow": "order", "n": n},
                                              "ordine #%s" % n)
                if response is None:
                    response = {"order": order, "job": jobs.operation(
                        desk.repo, "order", {"n": n}, desk.me, desk.cwd, desk.agent)}
                self._send(202, response)
            elif item and parts[1] == "issue" and parts[3] == "analyze":
                n = int(parts[2])
                response = self._chat_handoff(desk, "issue-analyze", n, {},
                                              "issue-analyze #%s" % n)
                if response is None:
                    response = {"job": jobs.analyze_issue(
                        desk.repo, n, desk.me, desk.cwd, desk.agent)}
                self._send(202, response)
            elif parts == ["api", "fetch"]:
                # explicit re-read of the provider, on the caller's demand; a
                # PR that moved owes its analysis again, and only that one
                snapshot = self.desk.snapshot(refresh=True)
                Handler.read_at = time.monotonic()
                if self.prepare_on_fetch:
                    self.desk.prepare_async()
                self._send(200, dict(snapshot, refetched=True))
            elif parts == ["api", "prepare"]:
                kinds = [k for k in body.get("kinds") or preparation.KINDS
                         if k in preparation.KINDS]
                if not kinds:
                    self._send(400, {"error": "unknown preparation kind"})
                    return
                self.desk.prepare_async(tuple(kinds))
                self._send(202, {"started": kinds})
            elif parts == ["api", "rows"]:
                paths = [str(d.run_triage()) for d in self.desk.members]
                self._send(200, {"path": paths[0], "paths": paths})
            elif parts == ["api", "shutdown"]:
                self._send(200, {"bye": True})
                threading.Thread(target=stop_server,
                                 args=(self.server,), daemon=True).start()
            elif parts == ["api", "run"]:
                self._run(body)
            elif parts == ["api", "review"]:
                self._review(body)
            elif parts == ["api", "close"]:
                self._close(body)
            elif parts == ["api", "ping"]:
                self._send(200, {"pong": body.get("token") or "",
                                 "mode": "detached"})
            elif parts == ["api", "triage"]:
                flow = body.get("flow", "pr-triage")
                if flow not in ("pr-triage", "issue-triage"):
                    self._send(400, {"error": "unknown triage flow"})
                    return
                # the fresh read and the grid are the job's first phase: they
                # cost seconds on a real queue, and a click must not hold them
                # open. The model is asked only for what the export still owes
                ids = [jobs.triage(d.repo, flow, lambda d=d: d.run_triage(flow), d.me,
                                   d.cwd, d.agent) for d in self.desk.members]
                self._send(202, {"job": ids[0], "jobs": ids})
            else:
                self._send(404, {"error": "not found"})
        except Exception as exc:
            self._send(502, {"error": str(exc)})

    def _can_work(self, desk):
        """A write runs in the repository's own clone, or not at all."""
        if desk.clone:
            return True
        self._send(409, {"error": "%s non ha un clone locale: si legge e si analizza, "
                                  "ma lavora, pr-loop e merge restano spenti" % desk.repo})
        return False

    def _run_groups(self, body):
        """The rows chosen by hand, per repository, in the order clicked:
        `items` [{repo, n}] across the scope, or `ns` on one repository."""
        if body.get("items"):
            groups = []
            for entry in body["items"]:
                desk = self.desk.member(entry.get("repo"))
                group = next((g for g in groups if g[0] is desk), None)
                if group is None:
                    group = (desk, [])
                    groups.append(group)
                group[1].append(int(entry["n"]))
            return groups
        return [(self.desk.member(body.get("repo")),
                 [int(n) for n in (body.get("ns") or [])])]

    def _run(self, body):
        flow = body.get("flow", "pr-loop")
        if flow not in ("pr-loop", "issue-loop"):
            self._send(400, {"error": "unknown run flow"})
            return
        try:
            groups = self._run_groups(body)
        except KeyError as exc:
            self._send(400, {"error": str(exc)})
            return
        for desk, ns in groups:
            if not self._can_work(desk):
                return
            held = desk.rows_in_loops(deskstate.loop_key(flow, ns))
            taken = [n for n in ns if n in held]
            if taken:
                self._send(409, {"error": "%s: già in un loop aperto, si rilancia quando finisce"
                                          % " ".join("#%d" % n for n in taken)})
                return
        # rows chosen by hand: the loop works exactly those, in this order,
        # and stops — one loop per repository, each in its own clone.
        # Clamped here too: the page is an input.
        batch = max(1, min(int(body.get("batch") or 1), MAX_BATCH))
        responses = []
        for desk, ns in groups:
            label = "%s · %d scelte" % (flow, len(ns)) if ns else flow
            response = self._chat_handoff(
                desk, "run", None, {"flow": flow, "ns": ns, "batch": batch}, label,
                key=deskstate.loop_key(flow, ns))
            if response is None:
                response = {"job": jobs.operation(
                    desk.repo, flow, {"ns": ns, "batch": batch},
                    desk.me, desk.cwd, desk.agent),
                    "flow": flow, "ns": ns, "batch": batch, "label": label}
            responses.append(dict(response, repo=desk.repo))
        self._send(202, responses[0] if len(responses) == 1 else
                   {"runs": responses, "flow": flow, "batch": batch})

    def _item_groups(self, items):
        """[(desk, [item])] per repository, in click order; every item's `n`
        an int."""
        groups = []
        for entry in items:
            if not isinstance(entry, dict):
                raise ValueError("ogni riga è un oggetto {repo, n}")
            desk = self.desk.member(entry.get("repo"))
            group = next((g for g in groups if g[0] is desk), None)
            if group is None:
                group = (desk, [])
                groups.append(group)
            group[1].append(dict(entry, n=int(entry["n"])))
        return groups

    def _review_refusal(self, desk, event, group):
        """(code, why) of the first row the click may not carry, or None.
        Exactly the rows shown, on the head shown, with the text shown."""
        targets = desk.review_targets()
        mine = {row["n"] for row in desk.queue()["rows"] if row.get("author") == desk.me}
        for item in group:
            n = item["n"]
            target = targets.get(n)
            if target is None:
                return 409, (("#%s è tua: si mergia, si sistema o si risponde, "
                              "non si approva" if n in mine else
                              "#%s non è una review che ti è chiesta") % n)
            if event == "skip":
                continue
            if not target.get("head") or item.get("head") != target["head"]:
                return 409, "#%s è cambiata dopo che l'hai vista: rileggila" % n
            text = item.get("body") or ""
            if not isinstance(text, str):
                return 400, "#%s: il testo deve essere una stringa" % n
            if event == "changes" and not text.strip():
                return 400, "#%s: manca la motivazione" % n
            if attribution.attributed(text):
                return 400, "#%s: il testo dice quale strumento l'ha scritto" % n
        return None

    def _review(self, body):
        """Approve, request changes or skip to tomorrow, from the desk. A
        review is public: it goes to the attached chat, which runs it with
        the command echoed, and only with one; a skip is the desk's own."""
        event, items = body.get("event"), body.get("items")
        if event not in REVIEW_EVENTS:
            self._send(400, {"error": "unknown review event"})
            return
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_REVIEW:
            self._send(400, {"error": "da 1 a %d righe per clic" % MAX_REVIEW})
            return
        try:
            groups = self._item_groups(items)
        except (KeyError, TypeError, ValueError) as exc:
            self._send(400, {"error": str(exc)})
            return
        for desk, group in groups:
            refusal = self._review_refusal(desk, event, group)
            if refusal:
                self._send(refusal[0], {"error": refusal[1]})
                return
        if event == "skip":
            for desk, group in groups:
                deskstate.skip_today(desk.repo, [item["n"] for item in group])
            self._send(200, {"skipped": [item["n"] for _, group in groups
                                         for item in group]})
            return
        if not all(deskstate.chat_listening(desk.repo, desk=desk.kind)
                   for desk, _ in groups):
            self._send(409, {"error": "serve la chat collegata: approvazioni e richieste "
                                      "di modifica partono da lì, con il comando visibile"})
            return
        responses = []
        for desk, group in groups:
            payload = {"event": event,
                       "items": [{"n": item["n"], "head": item["head"],
                                  "body": item.get("body") or ""} for item in group]}
            label = "%s %s" % (REVIEW_EVENTS[event],
                               " ".join("#%s" % item["n"] for item in group))
            response = self._chat_handoff(desk, "review", None, payload, label,
                                          key="review:%s" % event)
            if response is None:
                self._send(409, {"error": "la chat collegata non risponde più"})
                return
            responses.append(dict(response, repo=desk.repo))
        self._send(202, responses[0] if len(responses) == 1 else {"reviews": responses})

    def _close(self, body):
        """Close the issues a merged PR already fixed, each with the comment
        shown: public like a review, so only through the attached chat."""
        items = body.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_REVIEW:
            self._send(400, {"error": "da 1 a %d righe per clic" % MAX_REVIEW})
            return
        try:
            groups = self._item_groups(items)
        except (KeyError, TypeError, ValueError) as exc:
            self._send(400, {"error": str(exc)})
            return
        for desk, group in groups:
            targets = desk.close_targets()
            for item in group:
                text = item.get("body")
                if item["n"] not in targets:
                    self._send(409, {"error": "#%s non risulta già risolta da una PR "
                                              "mergiata" % item["n"]})
                    return
                if not isinstance(text, str) or not text.strip():
                    self._send(400, {"error": "#%s: manca il commento di chiusura" % item["n"]})
                    return
                if attribution.attributed(text):
                    self._send(400, {"error": "#%s: il testo dice quale strumento "
                                              "l'ha scritto" % item["n"]})
                    return
        if not all(deskstate.chat_listening(desk.repo, desk=desk.kind) for desk, _ in groups):
            self._send(409, {"error": "serve la chat collegata: le chiusure partono da lì, "
                                      "con il comando visibile"})
            return
        responses = []
        for desk, group in groups:
            payload = {"items": [{"n": item["n"], "body": item["body"]} for item in group]}
            label = "chiudi %s" % " ".join("#%s" % item["n"] for item in group)
            response = self._chat_handoff(desk, "close", None, payload, label,
                                          key="close:issues")
            if response is None:
                self._send(409, {"error": "la chat collegata non risponde più"})
                return
            responses.append(dict(response, repo=desk.repo))
        self._send(202, responses[0] if len(responses) == 1 else {"closes": responses})

    def _analyze_pr(self, desk, n):
        # the payload is a callable: an attached chat needs the context in its
        # record, a one-shot job reads it in its own thread, and a click that
        # goes nowhere pays for neither
        response = self._chat_handoff(desk, "analyze", n, self._analysis_payload(desk, n),
                                      "pr-analyze #%s" % n)
        if response is None:
            response = {"job": jobs.analyze_pr(desk.repo, n, desk.me, desk.cwd, desk.agent,
                                               lambda: desk.analysis_inputs(n))}
        self._send(202, response)

    def _analysis_payload(self, desk, n):
        def build():
            keys, context = desk.analysis_inputs(n)
            return {"analysis_keys": keys, "context": context}
        return build

    def _chat_handoff(self, desk, kind, n, payload, label, key=None):
        """Route the click to the attached chat instead of a one-shot agent.

        Triage never comes through here: its artifacts are the desk's own
        cells, so it stays on the independent agent whatever the chat state.

        Only a chat that is heartbeating may take a NEW click: a conversation
        that ended mid-request leaves a `taken` record nothing expires, and
        routing to it enqueues clicks nobody will ever read — no job, no
        progress, a mute panel. A click it never claimed goes back too.

        A callable payload reads the provider, seconds on a cold desk: the
        record is enqueued as `preparing` at once and a thread fills it in,
        so the click is answered in milliseconds here as it is for a job.

        The click lands in the ledger of the repository it is about, so a
        chat listening to a whole scope claims it there.

        Returns the response to send, or None when no chat is listening and
        the caller must start the job as before."""
        key = key or deskstate.request_key(kind, n)
        deskstate.reclaim_request(desk.repo, key)
        if not deskstate.chat_listening(desk.repo, desk=desk.kind):
            return None
        lazy = callable(payload)
        record, created = deskstate.request(
            desk.repo, key, kind, n, label, via="chat",
            payload=None if lazy else payload,
            status="preparing" if lazy else "queued", desk=desk.kind)
        if record is None:
            return None
        if created:
            notify.notify(desk.repo,
                          "%s → in coda alla chat collegata" % label, n)
            if lazy:
                threading.Thread(target=self._prepare_request,
                                 args=(desk, key, payload, record["id"]),
                                 daemon=True).start()
        return {"queued": True, "via": "chat", "request": key,
                "created": created, "at": record["at"]}

    def _prepare_request(self, desk, key, build, request_id):
        try:
            payload = build()
        except Exception as exc:
            deskstate.close_request(desk.repo, key, "failed",
                                    "contesto non letto: %s" % str(exc)[:160],
                                    request_id=request_id)
            return
        deskstate.ready_request(desk.repo, key, payload, request_id)

    def _model_key(self, desk, n, artifact):
        row = next((row for row in desk.queue()["rows"]
                    if row["n"] == n), None)
        key = (row or {}).get("model_keys", {}).get(artifact)
        if key is not None or artifact != "analysis":
            return key
        rows, _, _, gates = desk._queue_facts(complete_gates=True)
        decorate(rows, desk.me, gates)
        row = next((row for row in rows if row["n"] == n), None)
        return (row or {}).get("model_keys", {}).get(artifact)


def held_elsewhere(repos, kind):
    """The member repositories another live server already serves as this
    kind of desk: two desks registering on one ledger would steal each
    other's clicks and close each other's chat ears."""
    held = []
    for repo in repos:
        state = deskstate.load(repo)
        mark = (state.get("desks") or {}).get(kind) or {}
        if kind in deskstate.live_desks(repo, state) and mark.get("pid") != os.getpid():
            held.append((repo, mark.get("port")))
    return held


def build_desks(repos=(), orgs=(), folder=None, clones=(), provider=None, me=None,
                kind="pr", agent="auto"):
    """The scope's name and one Desk per member, as the server builds them."""
    name, members = scopelib.build(repos=list(repos), orgs=list(orgs), folder=folder,
                                   clone_roots=list(clones), provider=provider,
                                   get_provider=get_provider)
    launch = str(Path.cwd())
    if len(members) == 1 and not members[0]["cwd"]:
        members[0]["cwd"] = launch      # one repository: the cwd is its checkout
    providers = {}

    def provider_of(member):
        key = (member["provider"], member["host"])
        if key not in providers:
            providers[key] = get_provider(*key)
        return providers[key]

    me = me or provider_of(members[0]).whoami()
    return name, [Desk(provider_of(m), m["repo"], me, m["cwd"] or launch, chat=False,
                       kind=kind, agent=agent, clone=bool(m["cwd"]))
                  for m in members]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", action="append", default=[],
                        help="[host/]owner/repo, repeatable (default: the origin of the cwd)")
    parser.add_argument("--org", action="append", default=[], metavar="[HOST/]OWNER",
                        help="every repository of the owner with an open issue or PR, "
                             "repeatable")
    parser.add_argument("--folder", metavar="DIR",
                        help="every clone directly under DIR (the default when the cwd "
                             "is a folder of clones and not a checkout)")
    parser.add_argument("--clones", action="append", default=[], metavar="DIR",
                        help="where else to look for the members' clones")
    parser.add_argument("--provider", choices=tuple(PROVIDERS),
                        help="force the service; default: the one the origin's host names")
    parser.add_argument("--desk", default="pr", choices=("pr", "issue"),
                        help="which desk this server is: pr (default) or issue")
    parser.add_argument("--port", type=int, default=0,
                        help="strict port; default: 8399 (pr) or 8398 (issue) when "
                             "free, else a free one the OS picks")
    parser.add_argument("--idle-exit", type=int, default=IDLE_EXIT, metavar="SECONDS",
                        help="exit after this long without a request somebody made "
                             "(a background poll does not count) and with no job "
                             "running (default 7200; 0 disables)")
    parser.add_argument("--refresh-after", type=int, default=REFRESH_AFTER, metavar="SECONDS",
                        help="while the desk is looked at, read the provider again and "
                             "prepare what moved once the last read is this old "
                             "(default 1800; 0 disables)")
    parser.add_argument("--me", help="login to triage for (default: the authenticated user)")
    parser.add_argument("--chat", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--agent", default="auto", choices=("auto", "claude", "codex"),
                        help="headless agent used outside chat mode")
    parser.add_argument("--keep-state", action="store_true",
                        help="keep the previous session's analyses/feed instead "
                             "of starting empty")
    parser.add_argument("--no-prefetch", action="store_true",
                        help="do not warm the provider cache at boot")
    parser.add_argument("--no-prepare", action="store_true",
                        help="do not start the analyses the desk owes at boot, nor "
                             "after a re-read (they wait for POST /api/prepare)")
    parser.add_argument("--keep-cache", action="store_true",
                        help="reuse the previous run's provider cache instead "
                             "of reading the provider again (offline work)")
    args = parser.parse_args()

    name, desks = build_desks(args.repo, args.org, args.folder, args.clones,
                              args.provider, args.me, args.desk, args.agent)
    me = desks[0].me
    repos = [d.repo for d in desks]
    server, running = open_server(args.desk, name, args.port)
    if running:
        sys.stderr.write("%s desk already running for %s\n%s desk on %s\n"
                         % (args.desk, name, args.desk, running))
        return
    held = held_elsewhere(repos, args.desk) if len(repos) > 1 else []
    if held:
        server.server_close()
        raise SystemExit("%s: un %s desk è già aperto su %s — chiudilo prima di aprire "
                         "lo scope %s" % (", ".join(r for r, _ in held), args.desk,
                                          " ".join("http://127.0.0.1:%s" % p for _, p in held),
                                          name))
    port = server.server_address[1]
    swept = deskstate.sweep_legacy()
    for repo in repos:
        jobs.reconcile(repo)
        if not args.keep_state:
            deskstate.reset(repo)
    cache_action = ("kept" if args.keep_cache else
                    ",".join(sorted({cache.reset(repo) for repo in repos})))

    desk = desks[0] if len(desks) == 1 else ScopeDesk(name, desks, me, args.desk, args.agent)
    Handler.desk = desk
    Handler.last_request = Handler.read_at = time.monotonic()
    stopping = threading.Event()

    def request_stop(*_):
        if not stopping.is_set():
            stopping.set()
            threading.Thread(target=stop_server,
                             args=(server,), daemon=True).start()

    def reread():
        try:
            desk.snapshot(refresh=True)
            if Handler.prepare_on_fetch:
                desk.prepare_async()
        except Exception as exc:
            sys.stderr.write("desk re-read failed: %s\n" % str(exc)[:200])

    def idle_watch():
        while not stopping.wait(60):
            if refresh_due(Handler.read_at, Handler.last_request, time.monotonic(),
                           args.refresh_after):
                Handler.read_at = time.monotonic()
                threading.Thread(target=reread, daemon=True).start()
            if idle_expired(Handler.last_request, time.monotonic(),
                            args.idle_exit, [j for r in repos for j in jobs.active(r)]):
                sys.stderr.write("%s desk idle for %d min with no job running, "
                                 "exiting\n" % (args.desk, args.idle_exit // 60))
                request_stop()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    threading.Thread(target=idle_watch, daemon=True).start()
    if not args.no_prefetch:
        desk.prefetch()
    Handler.prepare_on_fetch = not args.no_prepare
    if not args.no_prepare:
        desk.prepare_async()
    for repo in repos:
        deskstate.register_desk(repo, args.desk, port)
    if len(repos) > 1:
        deskstate.register_scope(name, args.desk, port,
                                 [{"repo": d.repo, "cwd": d.cwd if d.clone else None,
                                   "clone": d.clone} for d in desks])
    sys.stderr.write("%s desk on http://127.0.0.1:%s  repo=%s me=%s provider=%s "
                     "cache=%s%s\n"
                     % (args.desk, port, name, me, desk.provider.name, cache_action,
                        "  repos=%s" % ",".join(repos) if len(repos) > 1 else ""))
    if swept:
        sys.stderr.write("swept %d session file(s) the old layout left in "
                         "~/.local/state\n" % swept)
    sys.stderr.flush()
    try:
        server.serve_forever()
    finally:
        jobs.shutdown()
        server.server_close()
        for repo in repos:
            deskstate.desk_stopped(repo, args.desk)


if __name__ == "__main__":
    main()
