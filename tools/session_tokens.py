#!/usr/bin/env python3
"""Measure how many tokens the skill puts into Claude Code sessions, from their transcripts (#35).

Usage:
    python3 tools/session_tokens.py --static
        sizes of SKILL.md and every reference, in tokens (estimated from characters)
    python3 tools/session_tokens.py [--projects ~/.claude/projects] [--json out.json] [FILE.jsonl ...]
        read the transcripts (default: every one under --projects that loaded the skill) and report
        what the skill added to each session's context

What is counted, per transcript:
- the API calls (one per assistant message id) and their billed input: fresh input, cache writes
  and cache reads, from the `usage` Claude Code records;
- each piece of skill content that entered the context: the SKILL.md body when the skill loads, a
  Read (or cat/sed/head/grep) of a skill file, the analysis brief (ANALYSIS_PROMPT.md), and the
  output or the help text of a Bash command that runs one of the skill's scripts. A command with
  several printing parts that names a skill file is one row of its own ("chained commands"): its
  output cannot be divided between the parts, so the rows for files and scripts are a floor;
- its carried cost: its tokens times the API calls that followed while it stayed in the context
  (until the next compaction). Every later call re-reads it from the cache, so this, not its size,
  is what it costs.

Calibration: tokens are estimated as characters / 2.4. That ratio was measured on 2026-12-08
from 122 local transcripts (Claude Opus 5.x): wherever one tool result entered between two API calls,
the growth of the billed context, less the call's own output tokens, was compared with the result's
characters. The median was 2.3 to 2.5 for Bash, Read, script output, references and SKILL.md.
Re-measure with --calibrate after a model change.

The report names only skill files and script names, never commands, paths or text from the
transcripts, which hold client data. Standard library only.
"""
import argparse
import collections
import glob
import json
import os
import re
import sys

sys.dont_write_bytecode = True
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(REPO, "skill", "ucdavis-proteomics-core-pipeline")
SKILL_NAME = "ucdavis-proteomics-core-pipeline"
CHARS_PER_TOKEN = 2.4  # measured: see "Calibration" in the docstring
SKILL_LOAD_MARK = "Base directory for this skill"
# A reader command (cat, sed, ...) up to the next ; & | and the skill file it names.
READER = re.compile(r"(?:^|[;&|(]\s*)(?:cat|sed|head|tail|grep|rg|less|awk)\b[^;&|]*")
SKILL_FILE = re.compile(SKILL_NAME + r"/(?:[^/\s\"']+/)*?((?:references|scripts|presets)/[\w.\-/]+|SKILL\.md)")
REL_FILE = re.compile(r"(?<![\w/.])((?:references|scripts|presets)/[\w.\-/]+)")
VERSION = re.compile(SKILL_NAME + r"/([0-9]+\.[0-9]+\.[0-9]+)(?=[/\s\"\\]|$)")
UNKNOWN = "a skill file not in this release"
BRIEF = "analysis brief (ANALYSIS_PROMPT.md)"
CHAINED = "chained commands that name a skill file (output not divisible)"
HELP = re.compile(r"\s(?:--help|-h)(?:\s|$)")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?\n\2[ \t]*(?=\n|$)", re.S)
SILENT = re.compile(r"(?:cd|source|\.|export|mkdir)\s|[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|\S*)$")


def tokens(n_chars):
    return round(n_chars / CHARS_PER_TOKEN)


def skill_files(skill=SKILL):
    """The skill's own files, as paths relative to it (SKILL.md, references/x.md, scripts/y.py).

    Only these names are ever printed: a path in a transcript that merely looks like a skill file
    (a client's own references/ folder) is reported as UNKNOWN, never by its name."""
    out = {"SKILL.md"}
    for sub in ("references", "scripts", "presets"):
        for p in glob.glob(os.path.join(skill, sub, "**", "*"), recursive=True):
            if os.path.isfile(p):
                out.add(os.path.relpath(p, skill))
    return out


def _text_len(content):
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(len(b.get("text", "")) for b in content if isinstance(b, dict))
    return 0


def _known(rel, known):
    return rel if rel in known else UNKNOWN


def classify(tool, inp, known):
    """The skill item a tool call's result belongs to, or None when it is not skill content.

    known: skill_files(). A Bash command with one printing part counts as a read of the skill file
    it reads (cat, sed, ...), or else as the output (or the help text) of the skill script it runs.
    One with several printing parts that names a skill file is CHAINED: see _parts()."""
    if tool == "Read":
        path = inp.get("file_path", "")
        m = SKILL_FILE.search(path)
        if m:
            return _known(m.group(1), known)
        return BRIEF if os.path.basename(path) == "ANALYSIS_PROMPT.md" else None
    if tool != "Bash":
        return None
    cmd = inp.get("command", "")
    found = []
    for seg in READER.findall(cmd):
        m = SKILL_FILE.search(seg)
        if m:
            found.append(_known(m.group(1), known))
            continue
        rels = [rel for rel in REL_FILE.findall(seg) if rel in known]
        if rels:
            found.append(rels[0])
        elif "ANALYSIS_PROMPT.md" in seg:
            found.append(BRIEF)
    ran = [name for name in re.findall(r"scripts/([\w.\-]+)", cmd) if "scripts/" + name in known]
    if not found and not ran:
        return None
    # One command with several parts gives one result, and the result cannot be divided between
    # the parts. Crediting it all to the first file named made a script's help text, or the
    # headings of five references, look like one script's output (#35, corrected 2026-12-08).
    if len(_parts(cmd)) > 1:
        return CHAINED
    if found:
        return found[0]
    return ("help: " if HELP.search(cmd) else "output: ") + ran[0]


def _parts(cmd):
    """The parts of a shell command that can print: split at ; && || and line ends, with here-document
    bodies taken out and the silent parts (cd, source, export, mkdir, a bare assignment) dropped.
    A split inside a quoted string counts as two parts, so a doubtful command reads as chained."""
    cmd = HEREDOC.sub(" <<HERE", cmd)
    return [s for s in (x.strip() for x in re.split(r";|&&|\|\||\n", cmd)) if s and not SILENT.match(s)]


def analyse(path, known):
    """One transcript: its API calls, billed input and the skill items that entered its context."""
    calls = []          # context size of each API call
    seen_ids = set()
    counted_own = set()
    pending = {}        # tool_use id -> (item, index of the call that asked for it)
    tools_per_call = collections.Counter()
    items = []          # [item, tokens, call index it entered at, segment, asking call or None]
    segment = 0
    usage = collections.Counter()
    loaded = False
    versions = collections.Counter()
    load_versions = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            kind = d.get("type")
            if kind == "system" and d.get("subtype") == "compact_boundary":
                segment += 1
                continue
            msg = d.get("message") or {}
            content = msg.get("content")
            if kind == "assistant":
                mid = msg.get("id")
                u = msg.get("usage") or {}
                ctx = (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                       + u.get("cache_read_input_tokens", 0))
                if mid and mid not in seen_ids and ctx:  # ctx 0: a <synthetic> error or interrupt
                    seen_ids.add(mid)
                    calls.append((ctx, segment))
                    for k in ("input_tokens", "cache_creation_input_tokens",
                              "cache_read_input_tokens", "output_tokens"):
                        usage[k] += u.get(k, 0)
                own = sum(len(b.get("text", "")) if b.get("type") == "text"
                          else len(json.dumps(b.get("input") or {})) if b.get("type") == "tool_use" else 0
                          for b in content or [] if isinstance(b, dict))
                # Thinking is stored without its text, so the call's output_tokens, which counts it,
                # is the better measure. A message is stored as several records with the same usage.
                if mid and mid not in counted_own and calls:
                    counted_own.add(mid)
                    own = max(tokens(own), u.get("output_tokens", 0))
                    if own:
                        items.append(["other: (the model's own turns, with its thinking)", own, len(calls), segment, None])
                for b in content or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        item = classify(b.get("name"), b.get("input") or {}, known)
                        if b.get("name") == "Skill" and (b.get("input") or {}).get("skill", "").endswith(SKILL_NAME):
                            item = "SKILL.md (skill load)"
                        if item:
                            versions.update(VERSION.findall(json.dumps(b.get("input") or {})))
                        if not item:
                            name = b.get("name") or "?"
                            item = "other: " + ("__".join(name.split("__")[:2]) if name.startswith("mcp__") else name)
                        pending[b.get("id")] = (item, len(calls) - 1)
                        tools_per_call[len(calls) - 1] += 1
                continue
            if kind != "user":
                continue
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            if not isinstance(content, list):
                continue
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                    item, asked = pending.pop(b["tool_use_id"])
                    if item != "SKILL.md (skill load)":
                        items.append([item, tokens(_text_len(b.get("content"))), len(calls), segment, asked])
                elif (b.get("type") == "text" and d.get("isMeta") and SKILL_LOAD_MARK in b.get("text", "")
                      and SKILL_NAME in b.get("text", "")[:400]):
                    loaded = True
                    versions.update(VERSION.findall(b["text"][:400]))
                    load_versions.append(((VERSION.findall(b["text"][:400]) or ["?"])[0], tokens(len(b["text"]))))
                    items.append(["SKILL.md (skill load)", tokens(len(b["text"])), len(calls), segment, None])
                elif b.get("type") == "text" and calls:
                    items.append(["other: (user messages, reminders, other skills)", tokens(len(b["text"])),
                                  len(calls), segment, None])
    after = _calls_after(calls)
    firsts = {}
    for i, (ctx, seg) in enumerate(calls):
        firsts.setdefault(seg, (i, ctx))
    for it in items:
        # Text that entered before a segment's first call is part of that call's context, which
        # is counted as the segment's start below.
        it.append(0 if firsts.get(it[3], (None,))[0] == it[2] else after.get((it[2], it[3]), 0))
        # A call that ran several tools at once is shared among them.
        asked = it[4]
        it[4] = (calls[asked][0] // max(tools_per_call[asked], 1)
                 if asked is not None and 0 <= asked < len(calls) else 0)
    restarts = sum(ctx * after[(i, seg)] for seg, (i, ctx) in firsts.items() if i)
    skill = [it for it in items if not it[0].startswith("other: ")]
    other = [it for it in items if it[0].startswith("other: ")]
    base = calls[0][0] if calls else 0
    return {
        "file": path,
        "subagent": "/subagents/" in path,
        "loaded_skill": loaded,
        "skill_loads": load_versions,
        "skill_version": versions.most_common(1)[0][0] if versions else "",
        "api_calls": len(calls),
        "context_tokens": sum(c for c, _ in calls),
        "usage": dict(usage),
        "base_tokens": base,
        "base_carried": base * after.get((0, calls[0][1]), 0) if calls else 0,
        "restart_carried": restarts,
        "compactions": segment,
        "call_context": [c for c, _ in calls],
        "growth": sum(max(c for c, g in calls if g == seg) - ctx for seg, (i, ctx) in firsts.items()),
        "items": [{"item": i, "tokens": t, "carried": t * n, "calls_after": n, "at": at, "asked_by": by}
                  for i, t, at, _, by, n in skill],
        "other": [{"item": i, "tokens": t, "carried": t * n, "calls_after": n, "at": at, "asked_by": by}
                  for i, t, at, _, by, n in other],
    }


def _calls_after(calls):
    """(call index, segment) -> how many calls from that index on stay in that segment."""
    out, left = {}, collections.Counter(s for _, s in calls)
    for i, (_, seg) in enumerate(calls):
        out[(i, seg)] = left[seg]
        left[seg] -= 1
    for seg in set(s for _, s in calls) | {0}:
        out.setdefault((len(calls), seg), 0)
    return out


def is_development(path):
    """A transcript of work on the skill itself: this repository or one of its worktrees."""
    return any("UCD-Proteomics-AI-Skill" in part or "-worktrees-skill-" in part
               for part in path.split(os.sep))


def find_transcripts(projects):
    """Transcripts that loaded the skill (the Skill tool, or a Read of its SKILL.md or references)."""
    out = []
    needle = re.compile(r'"skill": ?"(?:[\w-]+:)?' + SKILL_NAME + '"|' + SKILL_NAME + r"/(?:[0-9][^/\"]*/)?(?:SKILL\.md|references/)")
    for path in glob.glob(os.path.join(projects, "**", "*.jsonl"), recursive=True):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if SKILL_NAME in line and needle.search(line):
                    out.append(path)
                    break
    return sorted(out)


def summarise(sessions):
    by_item = collections.defaultdict(lambda: {"reads": 0, "tokens": 0, "carried": 0, "asking": 0,
                                                "sessions": set()})
    for s in sessions:
        for it in s["items"]:
            key = it["item"]
            if key.startswith("scripts/"):
                key = "scripts (read as text)"
            r = by_item[key]
            r["reads"] += 1
            r["tokens"] += it["tokens"]
            r["carried"] += it["carried"]
            r["asking"] += it.get("asked_by", 0)
            r["sessions"].add(s["file"])
    return {k: dict(v, sessions=len(v["sessions"])) for k, v in by_item.items()}


def calibrate(sessions, min_tokens=1500):
    """Characters per token, per kind of content, measured where one tool result entered alone.

    Between two API calls the billed context grows by the earlier call's own output plus what
    entered after it. Where that is a single tool result of some size, its characters divided by
    the growth (less that output) is the ratio for that kind of text."""
    out = collections.defaultdict(list)
    for s in sessions:
        cc = s["call_context"]
        by = collections.defaultdict(list)
        for it in s["items"] + s["other"]:
            by[it["at"]].append(it)
        for at, its in by.items():
            own = [i for i in its if "own turns" in i["item"]]
            rest = [i for i in its if "own turns" not in i["item"]]
            if not 1 <= at < len(cc) or len(own) != 1 or len(rest) != 1 or rest[0]["tokens"] < min_tokens:
                continue
            grew = cc[at] - cc[at - 1] - own[0]["tokens"]
            if grew > 0:
                kind = rest[0]["item"]
                kind = ("SKILL.md or a reference" if kind.startswith(("references/", "SKILL.md"))
                        else "skill script output" if kind.startswith("output: ") else kind)
                out[kind].append(rest[0]["tokens"] * CHARS_PER_TOKEN / grew)
    return {k: (len(v), sorted(v)[len(v) // 2]) for k, v in out.items()}


def fmt(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1e4 else str(n)


def report(sessions, out=sys.stdout, top=0):
    total_ctx = sum(s["context_tokens"] for s in sessions)
    carried = sum(it["carried"] for s in sessions for it in s["items"])
    added = sum(it["tokens"] for s in sessions for it in s["items"])
    main = [s for s in sessions if not s["subagent"]]
    w = out.write
    w(f"Transcripts: {len(sessions)} ({len(main)} main sessions, {len(sessions) - len(main)} subagents)\n")
    w(f"API calls: {sum(s['api_calls'] for s in sessions)}; input read by them: {fmt(total_ctx)} tokens\n")
    w(f"Skill content added: {fmt(added)} tokens; carried by later calls: {fmt(carried)} "
      f"({100 * carried / max(total_ctx, 1):.1f}% of all input)\n\n")
    base = sum(s["base_carried"] for s in sessions)
    other = collections.Counter()
    for s in sessions:
        for it in s["other"]:
            other[it["item"][len("other: "):]] += it["carried"]
    rows = [("Each session's first call, re-read by every call (system prompt, tool list, CLAUDE.md, "
             "memory, first message)", base),
            ("Each compaction's restart, re-read until the next one (system prompt, tool list, the "
             "summary, the messages kept)", sum(s["restart_carried"] for s in sessions)),
            ("Skill content (SKILL.md, references, script output)", carried)]
    biggest = other.most_common(10)
    rows += [(k[1:-1].capitalize() if k.startswith("(") else f"Other tool output: {k}", v) for k, v in biggest]
    rows.append(("Other tool output: the rest", sum(other.values()) - sum(v for _, v in biggest)))
    rows.append(("Unattributed (the error of the token estimate, images, and anything not counted "
                 "above)", total_ctx - sum(v for _, v in rows)))
    w("| Where the input came from | Tokens read | Share |\n|---|--:|--:|\n")
    for k, v in rows:
        w(f"| {k} | {fmt(v)} | {100 * v / max(total_ctx, 1):.1f}% |\n")
    w(f"\nTokens are characters / {CHARS_PER_TOKEN}.\n")
    w("\nCarried: the item's tokens times the later calls that re-read them. Asking calls: the input "
      "of the calls that ran the tool, each of which re-read the whole context (shared among the "
      "tools of a call that ran several). That input is the context of the rows above, so this "
      "column overlaps them: it is the cost of making the call at all.\n\n")
    w("| Item | Reads | Sessions | Tokens added | Carried | Asking calls | Carried + asking, share of input |\n"
      "|---|--:|--:|--:|--:|--:|--:|\n")
    rows = sorted(summarise(sessions).items(), key=lambda kv: -(kv[1]["carried"] + kv[1]["asking"]))
    for k, r in rows[:top] if top else rows:
        w(f"| {k} | {r['reads']} | {r['sessions']} | {fmt(r['tokens'])} | {fmt(r['carried'])} | "
          f"{fmt(r['asking'])} | {100 * (r['carried'] + r['asking']) / max(total_ctx, 1):.2f}% |\n")
    loads = collections.defaultdict(list)
    for s in sessions:
        for v, t in s["skill_loads"]:
            loads[v].append(t)
    w("\n| Skill version | SKILL.md loads | Tokens per load |\n|---|--:|--:|\n")
    for v, t in sorted(loads.items()):
        w(f"| {v} | {len(t)} | {fmt(min(t))}" + (f" to {fmt(max(t))}" if max(t) != min(t) else "") + " |\n")
    w("\n| Session | Version | Subagent | Calls | Input | Skill added | Skill carried | Share |\n|---|---|---|--:|--:|--:|--:|--:|\n")
    ranked = sorted(sessions, key=lambda s: -sum(i["carried"] for i in s["items"]))
    for s in ranked[:top] if top else ranked:
        c = sum(i["carried"] for i in s["items"])
        w(f"| {os.path.basename(s['file'])[:14]} | {s['skill_version']} | {'yes' if s['subagent'] else ''} | {s['api_calls']} | "
          f"{fmt(s['context_tokens'])} | {fmt(sum(i['tokens'] for i in s['items']))} | {fmt(c)} | "
          f"{100 * c / max(s['context_tokens'], 1):.1f}% |\n")


def static(skill=SKILL, out=sys.stdout):
    rows = [("SKILL.md", os.path.join(skill, "SKILL.md"))]
    rows += [(os.path.relpath(p, skill), p) for p in sorted(glob.glob(os.path.join(skill, "references", "*")))]
    sizes = []
    for name, p in rows:
        with open(p, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        sizes.append((name, text.count("\n"), tokens(len(text))))
    out.write("| File | Lines | Tokens |\n|---|--:|--:|\n")
    for name, lines, tok in sorted(sizes, key=lambda r: -r[2]):
        out.write(f"| {name} | {lines} | {fmt(tok)} |\n")
    out.write(f"| **all** | {sum(r[1] for r in sizes)} | {fmt(sum(r[2] for r in sizes))} |\n")
    return sizes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--projects", default=os.path.expanduser("~/.claude/projects"))
    ap.add_argument("--static", action="store_true")
    ap.add_argument("--analyses-only", action="store_true",
                    help="skip transcripts of work on the skill itself (this repository and its worktrees)")
    ap.add_argument("--calibrate", action="store_true",
                    help="measure characters per token from the transcripts instead of reporting")
    ap.add_argument("--top", type=int, default=0, help="show only the N largest rows of each table")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    if a.static:
        static()
        return 0
    files = a.files or find_transcripts(a.projects)
    if a.analyses_only:
        files = [f for f in files if not is_development(f)]
    known = skill_files()
    sessions = [analyse(f, known) for f in files]
    sessions = [s for s in sessions if s["items"]]
    if a.calibrate:
        for k, (n, med) in sorted(calibrate(sessions).items(), key=lambda kv: -kv[1][0]):
            print(f"{k}: {med:.2f} characters per token (median of {n})")
        return 0
    report(sessions, top=a.top)
    if a.json:  # file names only: a project folder's name can name a client
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump([dict(s, file=os.path.basename(s["file"])) for s in sessions], fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
