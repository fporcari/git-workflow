"""Desk state — the file through which the skills talk to the dashboard.

TWO DIRECTORIES, and the split is what each thing costs to lose.

RUNTIME (a private dir under the OS temp dir, wiped by the OS): the provider
cache, the rows export, and one request/result JSON per explicit one-shot job.
Every one of them is either session-scoped by design or re-readable in
seconds, so none belongs in the user's home.

STATE (~/.local/state/git-workflow/<owner>__<repo>.json): the analyses, the
drafts, the orders, and the grid published by an explicit triage. That work is
expensive to lose and worth keeping across a relaunch, which is what
--keep-state is for.

The grid and the chase blocks are written by the DESK, on the explicit
triage run. The skills (pr-triage, pr-loop, issue-triage) add per PR what
only a model can produce: the one-line `what`, the diff-level analysis, the
review draft, `conflict_kind`, the issue findings. The server merges those
into the rows it serves, so the desk shows the skills' actual work instead of
placeholders.

Path: ~/.local/state/git-workflow/<owner>__<repo>.json

Schema (all keys optional):
{
  "generated": "2026-08-25T12:00:00",
  "session":   "PR triage · genropy · 2026-08-25",
  "prs":    {"1152": {"what": "...", "what_key": "...",
                      "analysis": "...", "analysis_key": "...", "draft": "...",
                      "next": "...", "plan": ["..."], "conflict_kind": "mechanical",
                      "conflict_key": "...", "verified_sha": "...",
                      "verified_at": "..."}},
  "issues": {"1156": {"type": "DEFECT", "finding": "...", "size": "EASY",
                      "phase": "SINGLE-PHASE"}},
  "grid":   {"generated": "...", "blocks": [{"id": "...", "rows": []}]},
  "chase":  {"genro": "@genro — 7 PR ferme dal ...:\n#1027 #1044 ..."}
}
"""

import os
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

import safejson


def _env_timeout(name, default):
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _env_dir(name, default):
    value = (os.environ.get(name) or "").strip()
    return Path(value).expanduser() if value else default


# the budget a click gets as a one-shot job, and therefore how long the same
# click may stay silent in an attached chat before that chat is presumed dead
ANALYZE_TIMEOUT = _env_timeout("GIT_WORKFLOW_ANALYZE_TIMEOUT", 900)
OPERATION_TIMEOUT = _env_timeout("GIT_WORKFLOW_OPERATION_TIMEOUT", 3600)
READ_ONLY_KINDS = ("analyze", "explain", "issue-analyze")

# the durable half is the only state that survives a run, so a test run
# points it somewhere throwaway and starts from nothing
STATE_DIR = _env_dir("GIT_WORKFLOW_STATE_DIR",
                     Path.home() / ".local" / "state" / "git-workflow")
# per-user, so two accounts on one machine never share a queue
RUNTIME_DIR = Path(tempfile.gettempdir()) / ("git-workflow-%s" % os.getuid())


def runtime_dir():
    """The private temp dir for session-scoped provider and job data."""
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    return RUNTIME_DIR


def runtime_path(repo, suffix):
    return runtime_dir() / ("%s__%s" % (repo.replace("/", "__"), suffix))


def state_path(repo):
    return STATE_DIR / ("%s.json" % repo.replace("/", "__"))


def load(repo):
    return safejson.read(state_path(repo))


def issue_analysis_fresh(record, updated):
    try:
        analyzed = datetime.fromisoformat(record.get("at", "").replace("Z", "+00:00"))
        activity = datetime.fromisoformat(updated.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return False
    return bool(analyzed.tzinfo and activity.tzinfo and analyzed >= activity)


def issue_analysis_reusable(record, updated):
    required = ("type", "finding", "size", "phase", "problem", "cause",
                "propose", "verify")
    return (issue_analysis_fresh(record, updated)
            and all(isinstance(record.get(key), str) and record[key].strip()
                    for key in required)
            and "decision" in record
            and (record["decision"] is None
                 or isinstance(record["decision"], str)))


DURABLE = ("grid", "chase", "prs", "issues", "runs", "desks")


def reset(repo):
    """Archive the previous session's ephemera so the desk starts clean:
    old feed lines, requests and working markers read as fresh data
    otherwise. The old file survives as .prev next to it.

    The TRIAGE is durable and stays: the grid re-verdicts itself on every
    read (the engine recomputes; a relaunch cannot make it lie) and the
    model's per-PR/per-issue notes are dated, so what has expired shows as
    expired instead of being thrown away with the session. So is the last
    report of each run: a relaunched desk is the commonest way to come back
    to a loop that ended in needs-input. `--keep-state`
    keeps everything, ephemera included."""
    path = state_path(repo)
    def mutate(state):
        if live_desks(repo, state) or any(
                chat_attached(repo, state, desk) for desk in ("pr", "issue")):
            return
        safejson.write(path.with_suffix(".json.prev"), state, indent=1)
        for key in list(state):
            if key not in DURABLE:
                del state[key]
    update(repo, mutate)


LEGACY_SUFFIXES = ("__cache.json", "__inbox.jsonl", "__watcher.alive",
                   "__rows.json")


def sweep_legacy():
    """Remove the session files an older layout left in the user's home.

    They used to sit next to the state file; they belong under the OS temp
    dir. Left behind they are dead weight that reads like live state — a
    stale cache in ~/.local/state is exactly the thing somebody debugs for
    twenty minutes. Returns how many it removed.
    """
    if not STATE_DIR.exists():
        return 0
    gone = 0
    for path in STATE_DIR.iterdir():
        if path.is_file() and path.name.endswith(LEGACY_SUFFIXES):
            try:
                path.unlink()
                gone += 1
            except OSError:
                pass
    return gone


def save(repo, state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    safejson.write(state_path(repo), state, indent=1)


def update(repo, mutate):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return safejson.update(state_path(repo), mutate, indent=1)


def apply(repo, mutate, state=None):
    return mutate(state) if state is not None else update(repo, mutate)


REQUEST_STALE = 1800
WORKING_STALE = 900          # a run that stopped saying anything
CLAIM_STALE = 7200           # a claim nobody renewed: its loop is gone
OPEN = ("preparing", "queued", "taken", "running")
CHAT_STALE = 45              # heartbeat older than this = no chat attached
CHAT_CLAIM_GRACE = 20        # a live wait loop claims within one heartbeat


def busy_ttl(kind):
    """How long a claimed request keeps the chat "attached" and its button
    locked: the same budget the click would have had as a one-shot job. A
    chat silent for longer than the job it replaces is presumed dead, and
    the record goes stale so the user can press again."""
    return ANALYZE_TIMEOUT if kind in READ_ONLY_KINDS else OPERATION_TIMEOUT


def expired(record, now=None):
    """True when an open record has outlived its budget: a queued click
    after REQUEST_STALE, a taken or parked one after the busy TTL of its kind."""
    status = record.get("status")
    now = now or time.time()
    if status == "taken":
        return now - record.get("taken_epoch", record.get("epoch", 0)) > busy_ttl(
            record.get("kind"))
    if status == "running":
        return now - record.get("running_epoch", record.get("epoch", 0)) > busy_ttl(
            record.get("kind"))
    if status in ("queued", "preparing"):
        return now - record.get("epoch", 0) > REQUEST_STALE
    return False


def effective(record):
    """The record as the desk should show it: an expired lock reads as
    `stale`, which the page already renders as "no outcome, press again"."""
    if expired(record):
        return dict(record, status="stale")
    return record


def _chat_busy(state, session):
    mark = (state.get("chats") or {}).get(session) or {}
    busy = mark.get("busy") or {}
    record = (state.get("requests") or {}).get(busy.get("key")) or {}
    return (record.get("session") == session and record.get("id") == busy.get("id")
            and record.get("status") == "taken" and not expired(record))


def chat_heartbeat(repo, session, desk="pr"):
    if not session or desk not in ("pr", "issue", "both"):
        raise ValueError("a session and desk are required")
    desks = ["pr", "issue"] if desk == "both" else [desk]
    def mutate(state):
        chats = state.setdefault("chats", {})
        owned = set((chats.get(session) or {}).get("desks", [])) | set(desks)
        for other, mark in chats.items():
            if other == session or not owned.intersection(mark.get("desks", [])):
                continue
            if (time.time() - mark.get("epoch", 0) <= CHAT_STALE
                    or _chat_busy(state, other)):
                raise ValueError("desk already attached to session %s" % other)
        mark = chats.setdefault(session, {})
        mark.update(session=session, desks=sorted(owned),
                    epoch=time.time(), at=time.strftime("%H:%M:%S"))
        return dict(mark)
    return update(repo, mutate)


def chat_detach(repo, session):
    update(repo, lambda state: (state.get("chats") or {}).pop(session, None))


def chat_attached(repo, state=None, desk="pr"):
    state = state if state is not None else load(repo)
    for session, mark in (state.get("chats") or {}).items():
        if desk in mark.get("desks", []) and (
                time.time() - mark.get("epoch", 0) <= CHAT_STALE
                or _chat_busy(state, session)):
            return dict(mark)
    return None


def chat_listening(repo, state=None, desk="pr"):
    state = state if state is not None else load(repo)
    for mark in (state.get("chats") or {}).values():
        if (desk in mark.get("desks", [])
                and time.time() - mark.get("epoch", 0) <= CHAT_STALE):
            return dict(mark)
    return None


def register_desk(repo, kind, port):
    """The server says it is up. Durable on purpose: the sibling desk's boot
    resets the ephemera, and the chat's ear must still see this one."""
    def mutate(state):
        desks = state.setdefault("desks", {})
        desks[kind] = {"pid": os.getpid(), "port": port,
                       "since": time.strftime("%Y-%m-%d %H:%M")}
        return dict(desks[kind])
    return update(repo, mutate)


def scope_path(name):
    slug = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    return STATE_DIR / "scopes" / ("%s.json" % slug)


def register_scope(name, kind, port, members):
    """A desk over several repositories says which ones, and where each is
    cloned: the chat's ear listens to all of them by the scope's name, and
    runs a click in the clone of the repository it names.
    `members` [{repo, cwd, clone}]."""
    path = scope_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)

    def mutate(record):
        record.update(name=name, repos=[m["repo"] for m in members],
                      members=[{"repo": m["repo"], "cwd": m.get("cwd"),
                                "clone": bool(m.get("clone"))} for m in members])
        record.setdefault("desks", {})[kind] = {
            "pid": os.getpid(), "port": port, "since": time.strftime("%Y-%m-%d %H:%M")}
        return dict(record)
    return safejson.update(path, mutate, indent=1)


def scope_members(name):
    record = safejson.read(scope_path(name))
    if not record.get("members"):
        raise ValueError("nessun desk ha mai aperto lo scope %s" % name)
    return list(record["members"])


def scope_repos(name):
    return [m["repo"] for m in scope_members(name)]


def desk_stopped(repo, kind):
    def mutate(state):
        mark = (state.get("desks") or {}).get(kind)
        if mark and mark.get("pid") == os.getpid():
            mark["stopped"] = time.strftime("%Y-%m-%d %H:%M")
    update(repo, mutate)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


def live_desks(repo, state=None):
    """The desk kinds whose server is running: registered, not stopped, and
    the pid still there (a killed server never gets to say it stopped).
    Checked by pid and not over HTTP: a probe would refresh the idle clock."""
    state = state if state is not None else load(repo)
    return sorted(kind for kind, mark in (state.get("desks") or {}).items()
                  if not mark.get("stopped") and _alive(mark.get("pid")))


def desks_closed(repo, state=None, desk="both"):
    """Desks were registered and none is running: the chat's ear can close."""
    state = state if state is not None else load(repo)
    kinds = {"pr", "issue"} if desk == "both" else {desk}
    return bool(kinds.intersection(state.get("desks") or {})) and not (
        kinds.intersection(live_desks(repo, state)))


def reclaim_request(repo, key):
    """Give back a click the chat never took, so a one-shot agent can run it."""
    def mutate(state):
        record = (state.get("requests") or {}).get(key)
        if (record and record.get("status") == "queued"
                and time.time() - record.get("epoch", 0) > CHAT_CLAIM_GRACE
                and not _chat_busy(state, record.get("session"))):
            record["status"] = "stale"
            return True
        return False
    return update(repo, mutate)


def _queued_for(state, session, desk):
    mark = (state.get("chats") or {}).get(session) or {}
    desks = set(mark.get("desks", []))
    if desk != "both":
        desks &= {desk}
    if not desks:
        return []
    return [(key, record) for key, record in (state.get("requests") or {}).items()
            if record.get("status") == "queued"
            and record.get("via") == "chat-session"
            and record.get("session") == session
            and record.get("desk") in desks and not expired(record)]


def request_waiting(repo, session, desk="pr"):
    """A click queued for this chat — read only, the claim stays listen's."""
    queued = _queued_for(load(repo), session, desk)
    return dict(queued[0][1], key=queued[0][0]) if queued else None


def claim_request(repo, session, desk="pr"):
    def mutate(state):
        if _chat_busy(state, session):
            return None
        queued = _queued_for(state, session, desk)
        if not queued:
            return None
        key, record = min(queued, key=lambda item: item[1].get("epoch", 0))
        taken_epoch = time.time()
        record.update(status="taken", taken_at=time.strftime("%H:%M:%S"),
                      taken_epoch=taken_epoch)
        state["chats"][session]["busy"] = {"key": key, "id": record["id"],
                                           "epoch": taken_epoch}
        return dict(record, key=key)
    return update(repo, mutate)


def _mark(ns, msg, items=None):
    return {"n": ns[0], "ns": list(ns), "items": items or {}, "msg": msg,
            "epoch": time.time(), "at": time.strftime("%H:%M:%S")}


def set_working(repo, n, msg="", loop=""):
    """Mark the PR (or issue) the chat is on RIGHT NOW.

    pr-loop walks the queue and the desk is the radar: the user wants to see
    which rows are under the needle without reading the feed line by line.

    While a batch is live, marking one of ITS numbers refines that item and
    leaves the set standing — otherwise every per-item progress line would
    collapse a batch of four back to a single glowing row.

    `loop` is the request key of the loop that speaks: each loop has a marker
    of its own, so two running side by side never erase each other's rows.
    """
    n = int(n)
    def mutate(state):
        marks = state.setdefault("workings", {})
        owner = next((key for key, mark in marks.items() if n in mark["ns"]
                      and (not loop or key == loop)), None)
        if owner is None:
            marks[loop] = _mark([n], msg, {str(n): msg})
            return marks[loop]
        mark = marks[owner]
        mark["items"][str(n)] = msg
        mark.update(epoch=time.time(), at=time.strftime("%H:%M:%S"))
        return mark
    return update(repo, mutate)


def set_working_batch(repo, ns, msg="", loop=""):
    """Mark the several rows a batch is working in parallel.

    One number would leave the other rows reading as idle while an agent is
    in a worktree on each of them — a desk that shows less than it knows is
    the one failure mode it exists to prevent. An empty batch is no batch:
    it clears the marker rather than leaving a headless one behind.
    """
    ns = [int(n) for n in ns]
    if not ns:
        clear_working(repo, loop)
        return None
    def mutate(state):
        marks = state.setdefault("workings", {})
        marks[loop] = _mark(ns, msg)
        return marks[loop]
    return update(repo, mutate)


def drop_marks(state, *loops):
    for loop in loops:
        (state.get("workings") or {}).pop(loop, None)


def clear_working(repo, *loops):
    """Drop the marker of the loops named; with none, the one nobody signed."""
    update(repo, lambda state: drop_marks(state, *(loops or ("",))))


def workings(repo, state=None):
    """The live markers, one per loop, the latest first. A marker nobody
    updated for a quarter of an hour is dropped: a highlight stuck on a row
    after the run died is worse than no highlight, because it reads as work
    in progress."""
    state = state if state is not None else load(repo)
    live = [dict(mark, loop=loop) for loop, mark in (state.get("workings") or {}).items()
            if time.time() - mark.get("epoch", 0) <= WORKING_STALE]
    return sorted(live, key=lambda mark: mark["epoch"], reverse=True)


def working(repo, state=None):
    """The marker written last, or None."""
    return next(iter(workings(repo, state)), None)


def loop_key(flow, ns=()):
    """The ledger key of a loop: one per set of numbers, so loops of the same
    kind run side by side and the same set pressed twice stays one request.
    Without numbers it is the loop over the whole queue, one at a time."""
    ns = sorted({int(n) for n in ns or ()})
    return "run:%s" % flow + (":%s" % "-".join(map(str, ns)) if ns else "")


def loop_requests(state, *flows):
    """[(key, record)] of the loops in the ledger, expired ones as stale."""
    return [(key, effective(record))
            for key, record in (state.get("requests") or {}).items()
            if key.startswith("run:") and (not flows or key.split(":")[1] in flows)]


def held_rows(state):
    """{n: key} of the rows an open loop was launched on."""
    return {int(n): key for key, record in loop_requests(state)
            if record.get("status") in OPEN
            for n in (record.get("payload") or {}).get("ns") or []}


def live_claims(state):
    """{loop: {n: claim}} without the claims nobody renewed."""
    now = time.time()
    live = {}
    for loop, items in (state.get("claims") or {}).items():
        kept = {n: claim for n, claim in items.items()
                if now - claim["epoch"] <= CLAIM_STALE}
        if kept:
            live[loop] = kept
    return live


def claim(repo, loop, n, things):
    """Reserve what item `n` of `loop` is about to touch. Returns the
    conflicts, [] when the claim was taken: the check and the write are one
    locked update, so two loops asking together cannot both be told yes.

    `things` are file paths, `base:<branch>` for a merge or a realign, and the
    item itself is always among them. Items of the same loop never conflict
    here: their order is the loop's own conflict graph."""
    wanted = set(things) | {"#%d" % int(n)}
    def mutate(state):
        claims = state["claims"] = live_claims(state)
        conflicts = [{"loop": other, "n": int(m), "on": sorted(wanted & set(held["things"]))}
                     for other, items in claims.items() if other != loop
                     for m, held in items.items() if wanted & set(held["things"])]
        if not conflicts:
            claims.setdefault(loop, {})[str(int(n))] = {
                "things": sorted(wanted), "epoch": time.time()}
        return conflicts
    return update(repo, mutate)


def release_claims(repo, loop, n=None):
    def mutate(state):
        claims = state.get("claims") or {}
        if n is None:
            claims.pop(loop, None)
        else:
            claims.get(loop, {}).pop(str(int(n)), None)
    update(repo, mutate)


def request(repo, key, kind, n=None, label="", via="agent", payload=None,
            status="queued", desk="pr", session=None):
    """Record a button press, and refuse a second one while the first is out.

    The ledger lives on the SERVER, not in the page: a click enqueues work
    for the chat, and the chat may take minutes. A lock kept in the browser
    is lost on reload, in a second tab, and by the user who presses again
    because nothing visibly happened — and every extra press is another
    event the chat has to work through.

    `preparing` is a click the server still owes a payload to: the chat may
    not claim it yet, and `ready_request` flips it to `queued`.

    Returns (record, created). created is False when one was already out.
    """
    def mutate(state):
        ledger = state.setdefault("requests", {})
        existing = ledger.get(key)
        if existing and existing.get("status") in OPEN:
            if not expired(existing):
                return existing, False
            existing["status"] = "stale"
        target = session
        if via == "chat":
            target = target or (chat_listening(repo, state, desk) or {}).get("session")
            if not target:
                return None, False
        record = {"id": uuid.uuid4().hex, "desk": desk, "session": target,
                  "kind": kind, "n": n, "label": label, "status": status,
                  "via": "chat-session" if via == "chat" else via, "payload": payload or {},
                  "at": time.strftime("%H:%M:%S"), "epoch": time.time()}
        ledger[key] = record
        return record, True
    return update(repo, mutate)


def ready_request(repo, key, payload, request_id=None):
    """The payload a click was waiting for is in: the chat may claim it now.
    The clock restarts here, so the claim grace counts from readiness."""
    def mutate(state):
        record = (state.get("requests") or {}).get(key)
        if (not record or record.get("status") != "preparing"
                or (request_id is not None and record.get("id") != request_id)):
            return None
        record.update(status="queued", payload=payload or {},
                      epoch=time.time())
        return dict(record)
    return update(repo, mutate)


def close_request(repo, key, status="done", report="", state=None, request_id=None):
    """The chat says how it went — this is what the desk shows in place of
    the lock."""
    def mutate(state):
        ledger = state.setdefault("requests", {})
        record = ledger.get(key) or {"kind": key.split(":")[0], "status": "queued"}
        if request_id is not None and record.get("id") != request_id:
            return None
        record.update(status=status, report=report,
                      closed_at=time.strftime("%H:%M:%S"))
        ledger[key] = record
        (state.get("claims") or {}).pop(key, None)
        return record
    return apply(repo, mutate, state)


def request_provider_refresh(repo, state=None):
    """Tell every open desk tab to force one fresh provider snapshot."""
    def mutate(state):
        state["provider_refresh"] = {
            "token": str(time.time_ns()), "at": time.strftime("%H:%M:%S")}
        return state["provider_refresh"]
    return apply(repo, mutate, state)


def request_key(kind, n):
    return "%s:%s" % (kind, n)


def annotate_requests(rows, state):
    """Attach every request outstanding or recently closed, keyed by kind, so
    the UI can lock the button it belongs to and show its outcome."""
    ledger = state.get("requests") or {}
    per_row = {}
    for key, record in ledger.items():
        kind, _, number = key.rpartition(":")
        if number.isdigit() and not key.startswith("run:"):
            per_row.setdefault(int(number), {})[kind] = effective(record)
    # oldest first and the open ones last: a row shows the loop it is in now,
    # or how the latest one ended
    for _, record in sorted(loop_requests(state), key=lambda item: (
            item[1].get("status") in OPEN, item[1].get("epoch", 0))):
        for n in (record.get("payload") or {}).get("ns") or []:
            per_row.setdefault(int(n), {})["run"] = record
    for row in rows:
        row["requests"] = per_row.get(row["n"], {})
    return rows


def add_order(repo, n, propose, draft, instruction):
    """Record the user's go-ahead on one PR. pr-loop reads pending orders as
    pre-authorized work: the click in the desk was the approval."""
    def mutate(state):
        orders = state.setdefault("orders", {})
        orders[str(n)] = {"propose": propose, "draft": draft,
                          "instruction": instruction, "status": "pending"}
        return orders[str(n)]
    return update(repo, mutate)


def skip_today(repo, ns):
    """A doubt the user put off to tomorrow: out of today's steps, first among
    tomorrow's."""
    today = datetime.now().date().isoformat()

    def mutate(state):
        for n in ns:
            state.setdefault("prs", {}).setdefault(str(n), {})["skipped"] = today
    return update(repo, mutate)


def record_verified(repo, n, sha):
    """The verification pass passed on THIS commit.

    It lives here and not in a review on the service: on a repo where nobody
    else reads the PR, a published report is the user signing his own work.
    The SHA is what keeps the proof pinned — the engine compares it with the
    head, so a push past it leaves the new code unverified and asks for the
    run again, exactly as a push voids an approval.
    """
    def mutate(state):
        note = state.setdefault("prs", {}).setdefault(str(n), {})
        note["verified_sha"] = sha
        note["verified_at"] = datetime.now().astimezone().isoformat(
            timespec="seconds")
        return dict(note)
    return update(repo, mutate)


def annotate_prs(rows, state):
    notes = state.get("prs") or {}
    for row in rows:
        row["skill"] = notes.get(str(row["n"]))
    return rows


def annotate_issues(rows, state):
    notes = state.get("issues") or {}
    for row in rows:
        row["skill"] = notes.get(str(row["n"]))
    return rows
