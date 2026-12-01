"""Causal observation selection. Only model-visible text and allowlisted local receipts are inputs."""
import hashlib
import json
import re


EVIDENCE_POLICIES = ("stable-evidence", "verified-evidence", "readiness-evidence")
EXCERPT_CHARS = 2800
WORDS = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{2,}")
STOP = set("the this that with from import have should issue test tests python bash testbed return true false"
           " print and for not you are can def class self none some will when would into file".split())
WRITE = re.compile(r"\.write_(?:text|bytes)\(|\bopen\([^\n]{0,160}?,\s*['\"][wax+]|\b(?:sed|perl)\s+-\w*i"
                   r"|\b(?:mv|cp|rm|tee|patch|apply_patch|touch|truncate)\s|\bgit (?:apply|checkout|reset|restore)\b"
                   r"|(?<![>&\d])>>(?!&)|(?<![>&\d])>(?![>&=])\s*(?:/|[\w.-])")
TEST = re.compile(r"\b(?:pytest|unittest|runtests(?:\.py)?|manage\.py\s+test)\b|(?:/tmp/|python\d? )[\w./-]*(?:repro|test)[\w.-]*\.py")
DIAGNOSTIC = re.compile(r"\b(?:traceback|error|failure|failed|expected|actual|passed|assertionerror|exception|"
                        r"not found|cannot import|collected|no tests|timeout)\b|\w+(?:Error|Exception)\b", re.I)
SOURCE = re.compile(r"^\s*(?:class |def |async def |@@|[+-][^+-]|File \")|[\w./-]+\.\w+:\d+")
STAMP = re.compile(r"[0-9a-f]{64}")
EMPTY_PATCH = hashlib.sha256(b"").hexdigest()
TEST_FILTER = re.compile(r"(?:head|tail)(?: -(?:n )?\d+)?")


def local_receipt(event):
    """Restrict trusted Docker accounting to local test observations and pipeline exits."""
    test = event.get("test") or {}
    scope = test.get("scope")
    if isinstance(scope, list) and all(isinstance(s,str) for s in scope):
        scope = " ".join(scope)
    if not isinstance(scope, str) or not scope or scope == "unknown":
        scope = test.get("invocation") or "unknown"
    codes = (event.get("pipeline") or {}).get("returncodes")
    return {"state": test.get("state") if test.get("state") in {"failed","error","passed"} else "unknown",
            "scope": scope, "exact_targets": list(test["scope"]) if isinstance(test.get("scope"),list) else [],
            "invocation":test.get("invocation"),
            "exits": codes if isinstance(codes,list) and all(type(c) is int for c in codes) else None}


def attach_receipts(messages, tools):
    """Join historical command receipts in order. Interrupted batches have no fabricated observations."""
    result, pending = [], {}
    interrupted = False
    index = 0
    for message in messages:
        if message["role"] == "assistant":
            if pending:
                raise ValueError("Unrendered tool result before a later assistant message")
            for call in message.get("tool_calls", []):
                if index >= len(tools):
                    raise ValueError("Missing tool execution record")
                command = json.loads(call["function"]["arguments"])["command"]
                event = tools[index]
                if event["index"] != index + 1 or event["command"] != command or call["id"] in pending:
                    raise ValueError("Tool receipt action identity mismatch")
                pending[call["id"]] = event
                index += 1
                if event.get("submitted") or event.get("status") in {"submitted","tool_timeout","environment_failure"}:
                    interrupted = True
                    break
        elif message["role"] == "tool":
            event = pending.pop(message["tool_call_id"],None)
            if not event or event["returncode"] != message.get("extra",{}).get("returncode"):
                raise ValueError("Tool receipt observation identity mismatch")
            message = with_receipt(message,event)
        elif message["role"] == "exit" and pending and not interrupted:
            raise ValueError("Unrendered tool receipt without an interrupted batch")
        result.append(message)
    if index != len(tools):
        raise ValueError("Unmatched execution records")
    return result


def with_receipt(message, event):
    receipt = local_receipt(event)
    extra = message.get("extra",{})
    if "local_evidence" in extra and extra["local_evidence"] != receipt:
        raise ValueError("Archived local evidence differs from execution receipt")
    return dict(message, extra=dict(extra, local_evidence=receipt))


def terms(text):
    return {s for s in WORDS.findall(text.lower()) if s not in STOP}


def excerpt(text, limit, issue, command, seen):
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    query = terms(command)
    ranked = []
    for i,line in enumerate(lines):
        words = terms(line)
        score = (7 * bool(DIAGNOSTIC.search(line)) + 4 * bool(SOURCE.search(line)) + 3 * min(3,len(words & issue))
                 + 2 * min(2,len(words & query)) + 2 * (line not in seen)
                 + 9 * (i == 0 or i == len(lines)-1))
        ranked.append((-score,i))
    kept = {}
    budget = limit - 120
    for _,i in sorted(ranked):
        line = lines[i]
        if len(line) > 540:
            line = line[:355] + " [...] " + line[-177:]
        if len(line) + 6 <= budget:
            kept[i] = line
            budget -= len(line) + 6
    rendered = []
    prev = -1
    for i,line in sorted(kept.items()):
        if i != prev+1:
            rendered.append("[…]")
        rendered.append(line)
        prev = i
    if prev < len(lines)-1:
        rendered.append("[…]")
    return f"[Evidence excerpt {len(kept)}/{len(lines)} lines; source order]\n" + "\n".join(rendered)


class AdaptiveEvidence:
    """Each observation is projected once. Changing a suffix never changes an earlier request prefix."""
    def __init__(self, name, *, excerpt_chars=EXCERPT_CHARS):
        if name not in EVIDENCE_POLICIES or type(excerpt_chars) is not int or excerpt_chars < 800:
            raise ValueError("Invalid evidence policy or observation budget")
        self.name, self.excerpt_chars = name, excerpt_chars
        self._reset()

    def _reset(self):
        self.keys, self.contents, self.commands = [], [], {}
        self.issue, self.seen, self.duplicates = set(), set(), {}
        self.version, self.epoch, self.index = None, 0, 0
        self.local, self.probes, self.versioned_tests = {}, {}, {}
        self.issue_text, self.previous_stamp = "", None
        self.first_changed_patch_seen = False
        self.batch_has_test_receipt = False

    def snapshot(self):
        # Projection and state are rebuilt deterministically from the canonical history on resume.
        return {"algorithm":self.name, "version":1, "excerpt_chars":self.excerpt_chars}

    def restore(self, state):
        if state != self.snapshot():
            raise ValueError("Incompatible evidence checkpoint")
        self._reset()

    def select(self, messages):
        keys = []
        for m in messages:
            extra = m.get("extra",{})
            calls = tuple((t["id"],t["function"]["arguments"]) for t in m.get("tool_calls",[]))
            keys.append((m["role"],m.get("content"),m.get("tool_call_id"),calls,extra.get("returncode"),
                         extra.get("workspace_patch_sha256"),extra.get("local_evidence")))
        if self.keys != keys[:len(self.keys)]:
            self._reset()
        for i in range(len(self.keys),len(keys)):
            role, content, call_id, calls, rc, stamp, receipt = keys[i]
            if role == "user" and not self.issue:
                task = re.search(r"<pr_description>(.*?)</pr_description>",content or "",re.S)
                self.issue_text = task[1] if task else content or ""
                self.issue = terms(self.issue_text)
            if role == "assistant":
                self.commands = {t:json.loads(args)["command"] for t,args in calls}
                self.batch_has_test_receipt = False
            if role == "tool" and isinstance(content,str):
                content = self._observe(content,self.commands.get(call_id,""),rc,stamp,receipt or {})
            self.contents.append(content)
        self.keys = keys
        return [m if content == m.get("content") else dict(m,content=content)
                for m,content in zip(messages,self.contents)]

    def _observe(self, text, command, rc, stamp, receipt):
        self.index += 1
        suspected = bool(WRITE.search(command))
        sealed = isinstance(stamp,str) and bool(STAMP.fullmatch(stamp))
        prior = self.version
        if sealed:
            self.version = ("patch",stamp)
        elif suspected:
            self.epoch += 1
            self.version = ("possible edit",self.epoch)
        # The first sealed boundary cannot certify checks from a prior unsealed segment.
        changed = self.version != prior and (prior is not None or self.index > 1)
        if changed:
            self.seen.clear()
            self.duplicates.clear()
        identity = (command,rc,hashlib.sha256(text.encode()).digest())
        reference = self.duplicates.get(identity)
        if reference and len(text) > 220 and not suspected:
            view = f"[Repeated observation {self.index}; same command, exit and output as observation {reference}.]"
        else:
            self.duplicates.setdefault(identity,self.index)
            # Failed probes and prospective edits keep more evidence than bulk exploration.
            limit = self.excerpt_chars
            if rc not in (None,0) or suspected or TEST.search(command):
                limit += limit // 2
            view = excerpt(text,limit,self.issue,command,self.seen)
        self.seen.update(text.splitlines())
        if self.name in ("verified-evidence", "readiness-evidence"):
            comparable = sealed and stamp == self.previous_stamp and len(self.commands) == 1
            note = self._verification(command,rc,receipt,changed,sealed,comparable)
            if note:
                view += "\n[Verification " + note + "]"
        if self.name == "readiness-evidence":
            # A test within a multi-action batch may precede the edit. Suppress on
            # ambiguity rather than claiming that the first changed patch lacks evidence.
            self.batch_has_test_receipt |= (receipt.get("state") in {"passed","failed","error"}
                                            or bool(receipt.get("invocation") and receipt.get("exits")))
            if sealed and stamp != EMPTY_PATCH and not self.first_changed_patch_seen:
                self.first_changed_patch_seen = True
                if not self.batch_has_test_receipt:
                    view += (f"\n[Readiness patch {stamp[:12]}; no repository pytest result "
                             "has been linked to this patch by the runtime.]")
        self.previous_stamp = stamp if sealed else None
        return view

    def _compare_to_base(self, command, receipt, stamp):
        invocation = receipt.get("invocation")
        targets = tuple(receipt.get("exact_targets") or ())
        parts = [p.strip() for p in command.strip().removeprefix("cd /testbed && ").split("|")]
        if (not targets or not isinstance(invocation,str) or parts[0] != invocation
                or not all(TEST_FILTER.fullmatch(p) for p in parts[1:])):
            return ""
        # Positive grammar excludes compound code, substitutions and nested shell actions.
        if not re.fullmatch(r"(?:python3? -m )?pytest(?: [a-zA-Z0-9_./:@%+=,-]+| 2>&1)+",invocation):
            return ""
        key = (command,targets)
        if key not in self.versioned_tests and len(self.versioned_tests) >= 32:
            del self.versioned_tests[next(iter(self.versioned_tests))]
        pair = self.versioned_tests.setdefault(key,{})
        is_base = stamp == EMPTY_PATCH
        old = pair.get(is_base)
        state = receipt["state"]
        if old and old[:2] == (stamp,state):
            return ""
        ambiguous = bool(old and old[0] == stamp and (old[1] != state or old[2]))
        pair[is_base] = stamp,state,ambiguous
        if set(pair) != {False,True} or pair[False][2] or pair[True][2]:
            return ""
        base, changed = pair[True], pair[False]
        return (f"same local command/scope on unchanged batch boundaries: empty base diff={base[1]}, "
                f"patch {changed[0][:12]}={changed[1]}; causal attribution unknown")

    def _verification(self, command, rc, receipt, changed, sealed, comparable):
        facts = []
        if changed and (self.local or self.probes):
            facts.append("earlier local checks may be stale after a source change or possible write")
            self.local.clear()
            self.probes.clear()
        state, scope = receipt.get("state","unknown"), receipt.get("scope","unknown")
        exits = receipt.get("exits") or []
        if state in {"passed","failed","error"}:
            previous = self.local.get(scope)
            if previous != state:
                facts.append(f"local pytest {state}; scope={scope[:180]}; overall task unverified")
                if previous and (previous=="passed") != (state=="passed"):
                    facts.append("conflicting local outcomes for this scope; cause unverified")
                self.local[scope] = state
                other = [key for key,value in self.local.items() if key!=scope and value in {"failed","error"}]
                if other and state=="passed":
                    facts.append(f"unresolved failing scope={other[-1][:140]}")
                explicit = [t for t in receipt.get("exact_targets",()) if t and t in self.issue_text]
                if explicit:
                    facts.append(f"issue names target {explicit[0][:120]}")
            if comparable:
                comparison = self._compare_to_base(command,receipt,self.version[1])
                if comparison:
                    facts.append(comparison)
        elif TEST.search(command) or (exits and any(exits[:-1]) and exits[-1]==0):
            signal = (rc,tuple(exits))
            if self.probes.get(command) != signal:
                self.probes[command] = signal
                if exits and any(exits[:-1]) and exits[-1]==0:
                    facts.append(f"pipeline earlier stage nonzero {exits}; final exit alone uninformative")
                else:
                    facts.append(f"probe exit={rc}; test scope/outcome unverified")
        if facts:
            version = f"{'batch-end' if sealed else 'last sealed'} patch {self.version[1][:12]}" if self.version and self.version[0]=="patch" else (
                f"inferred edit epoch {self.epoch}; tracked patch unobserved")
            return version + "; " + "; ".join(facts)
        return ""
