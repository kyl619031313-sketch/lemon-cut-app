"""Use the verified cut, source word times and script to repair high-confidence mistakes."""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

import cut
import delivery
import kept_caption
import review_rules
import script_ref
import verify_cut

MAX_ROUNDS = 2


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")


def matches_restart(earlier, later):
    allowed = 1 if len(earlier) >= 7 else 0
    return (len(earlier) == len(later)
            and sum(not script_ref.same_sound(a, b) for a, b in zip(earlier, later)) <= allowed)


def exact_sound(a, b):
    return len(a) == len(b) and all(script_ref.same_sound(x, y) for x, y in zip(a, b))


def heard_in(heard, start, end):
    return "".join(ch for ch, t in heard if start <= t < end)


def restart_at(window, prefix):
    speech = "".join(ch for ch, _ in window)
    n = len(prefix)
    return next((window[i][1] for i in range(len(speech) - n + 1)
                 if matches_restart(prefix, speech[i:i + n])), None)


def unfinished_tail(chunk):
    """An explicit break plus a complete word boundary in the original recording."""
    raw = review_rules.BREAK.sub("", chunk["text"])
    if raw == chunk["text"]:
        return None
    tail = cut.norm(re.split(r"[，。！？、,.!?；;]", raw)[-1])
    full = cut.heard_text(chunk)
    if not 6 <= len(tail) <= 24 or not full.endswith(tail) or full.count(tail) != 1:
        return None
    if review_rules.EMPHASIS.search(tail):
        return None
    prefix = full[:-len(tail)]
    words = [w for w in chunk.get("words", []) if cut.norm(w["w"])]
    if not words or any(not review_rules.interval(w) for w in words):
        return None
    size = 0
    for i, w in enumerate(words):
        if size == len(prefix):
            # cut.py searches ±0.12 s around the word gap midpoint.
            if i and w["s"] - words[i - 1]["e"] < .20:
                return None
            return prefix, tail
        size += len(cut.norm(w["w"]))
    return None


def repeat_candidate(edit, chunks, subs, heard, script):
    """Return the first unfinished phrase that a later kept take completes."""
    if not script:
        return None
    kept = edit["keep"]
    counts = Counter(k["i"] for k in kept)
    by_i = {c["i"]: c for c in chunks}
    pos = 0
    for left, right in zip(kept, kept[1:]):
        lines = left["text"].split("|")
        first, pos = pos, pos + len(lines)
        if (any(k.get("keep_text") or kept_caption.is_manual(k) or counts[k["i"]] != 1
                for k in (left, right)) or left["i"] >= right["i"]):
            continue
        source, later = by_i[left["i"]], by_i[right["i"]]
        if not 0 <= later["s"] - source["e"] <= 5:
            continue
        split = unfinished_tail(source)
        if not split:
            continue
        prefix, fragment = split
        n = len(fragment)
        later_text = cut.heard_text(later)
        right_text = script_ref.norm(right["text"])
        continuation = right_text[n:n + 4]
        if (len(continuation) < 4 or not matches_restart(fragment, later_text[:n])
                or not matches_restart(fragment, right_text[:n])
                or not exact_sound(later_text[n:n + 4], continuation)
                or not later.get("words")
                or not review_rules.source_phrase(later, later_text[:n + 4], "start")):
            continue
        ref_take = fragment + continuation
        if script.count(ref_take) != 1 or (prefix and prefix[-4:] + ref_take not in script):
            continue
        if not .2 <= subs[pos]["s"] - subs[first]["s"] <= 8:
            continue
        early = review_rules.hearing_window(heard, max(0, subs[first]["s"] - .15), subs[pos]["s"] - .16)
        late = heard_in(heard, subs[pos]["s"] - .15, subs[pos]["s"] + 3)
        t = restart_at(early, fragment)
        if t is None or continuation not in late:
            continue
        # Keep the original prefix, including its known spelling and line breaks.
        # Remove only whole subtitle lines here. If the join is ambiguous, leave it for a person.
        prefix_lines = []
        if prefix:
            for line in lines:
                prefix_lines.append(line)
                if exact_sound(script_ref.norm("".join(prefix_lines)), prefix):
                    break
            if not exact_sound(script_ref.norm("".join(prefix_lines)), prefix):
                continue
        suffix_caption = script_ref.norm("".join(lines[len(prefix_lines):]))
        if suffix_caption and not matches_restart(fragment, suffix_caption):
            continue
        return left["i"], prefix, fragment, prefix_lines, t
    return None


def apply_repeat(edit, repair):
    i, prefix, fragment, lines, _ = repair
    keeps = edit["keep"]
    index = next(n for n, k in enumerate(keeps) if k["i"] == i)
    if prefix:
        keeps[index].update(text="|".join(lines), keep_text=prefix, keep_at=0)
    else:
        keeps.pop(index)
    edit.setdefault("auto_fixed", []).append(f"#{i:02d} 剪后复核：剪掉未说完的「{fragment}」，保留后面的完整一遍")
    if isinstance(edit.get("review"), list):
        edit["review"] = [r for r in edit["review"] if r.get("i") != i or r.get("text") != fragment]


def propose(edit, chunks, subs, result, script):
    if (not edit.get("made_by") or edit.get("video") != "source.mp4"
            or [line for k in edit["keep"] for line in k["text"].split("|")] != [s["text"] for s in subs]
            or not result.get("heard_t") or any(p["kind"] == "sync" for p in result["problems"])):
        return None, []
    heard = review_rules.timed_hearing(result["heard_t"])
    if not heard:
        return None, []
    repeat = repeat_candidate(edit, chunks, subs, heard, script)
    if repeat:
        return repeat, []
    if not any(p["kind"] == "extra" for p in result["problems"]):
        return None, []
    changes, _ = kept_caption.restore(edit, chunks, subs, heard, script=script, only_confirmed=True)
    if changes and all(any(p["kind"] == "extra" and abs(p["t"] - change["t"]) < .08
                           for p in result["problems"]) for change in changes):
        return None, changes
    return None, []


def repair(directory, result, run, tools, python, model):
    """Stage and recheck up to two proposals. Publish only a clean, matching cut."""
    directory = Path(directory)
    names = ("edit.json", "cut.mp4", "subs.json", "verify.json")
    watched = (*names, "chunks.json", "文案.txt", "source.mp4", "audio16k.wav", "words.txt")

    def versions():
        return {n: (p.stat().st_mtime_ns, p.stat().st_size, p.stat().st_ino)
                for n in watched if (p := directory / n).is_file()}

    before = versions()
    original = result
    if (any(n not in before for n in names) or not result.get("heard_pcm_sha256")
            or before["verify.json"][0] < max(before[n][0] for n in names[:-1])):
        return original, False
    chunks_path = directory / "chunks.json"
    chunks = read(chunks_path)["chunks"]
    script = script_ref.norm(script_ref.spoken(script_ref.load(directory)))
    source = directory
    restored = list(result.get("restored_words", []))
    new_cut = False
    pending_repeat = None
    notices = []
    warnings = [w for w in result.get("warnings", []) if w["kind"] == "kept_word_uncertain"]
    with tempfile.TemporaryDirectory(prefix=".koubo-repair-", dir=directory, ignore_cleanup_errors=True) as tmp:
        stage = Path(tmp)
        try:
            for round_no in range(1, MAX_ROUNDS + 1):
                edit, subs = read(source / "edit.json"), read(source / "subs.json")
                repeat, changes = propose(edit, chunks, subs, result, script)
                if round_no == 1:
                    if not repeat and not changes:
                        return original, False
                    pcm = verify_cut.speech_pcm(directory / "cut.mp4")
                    if hashlib.sha256(pcm).hexdigest() != result["heard_pcm_sha256"]:
                        return original, False
                    del pcm
                    pending_repeat = repeat
                if not repeat and not changes:
                    break
                attempt = stage / str(round_no)
                attempt.mkdir()
                print(f"  剪后自动返修 {round_no}/{MAX_ROUNDS}，重新核对音画和字幕", flush=True)
                if repeat:
                    apply_repeat(edit, repeat)
                    notices.append(f"剪掉未说完的「{repeat[2]}」")
                    os.link(directory / "source.mp4", attempt / "source.mp4")
                    write(attempt / "edit.json", edit)
                    run([python, str(tools / "cut.py"), str(attempt / "edit.json"), str(chunks_path),
                         str(directory / "audio16k.wav"), str(attempt / "cut.mp4"), str(attempt / "subs.json")])
                    new_cut = True
                    restored.clear()
                    warnings.clear()
                else:
                    os.link(source / "cut.mp4", attempt / "cut.mp4")
                    write(attempt / "edit.json", edit)
                    write(attempt / "subs.json", subs)
                    restored.extend(changes)
                    notices.extend(f"字幕补回「{row['word']}」" for row in changes)
                run([python, str(tools / "verify_cut.py"), *(str(attempt / n) for n in names[1:]),
                     "--words", str(directory / "words.txt"), "--model", model, "--fix-timing"])
                result = read(attempt / "verify.json")
                source = attempt
                if not result["problems"]:
                    next_edit = read(source / "edit.json")
                    next_subs = read(source / "subs.json")
                    if not propose(next_edit, chunks, next_subs, result, script)[0]:
                        break
            if source != directory and not result["problems"] and not propose(
                    read(source / "edit.json"), chunks, read(source / "subs.json"), result, script)[0]:
                if versions() != before:
                    raise RuntimeError("返修期间剪辑材料已变化，请从剪辑步骤重新生成")
                if restored:
                    result["restored_words"] = restored
                result["warnings"].extend(warnings)
                write(source / "verify.json", result)
                publish = [n for n in names if new_cut or n != "cut.mp4"]
                backups = tempfile.mkdtemp(prefix=".koubo-repair-backup-", dir=directory)
                keep_backup = False
                try:
                    delivery._publish([(str(source / n), str(directory / n)) for n in publish], backups)
                except delivery.PublicationRecoveryError:
                    keep_backup = True
                    raise
                finally:
                    if not keep_backup:
                        shutil.rmtree(backups, ignore_errors=True)
                for notice in notices:
                    print("  自动返修通过：" + notice)
                return result, True
        except (SystemExit, OSError, ValueError) as exc:
            print(f"  自动返修未完成，保留此前的剪辑材料：{exc}", flush=True)
    if pending_repeat and not original["problems"] and versions() == before:
        t = pending_repeat[-1]
        original = {**original, "problems": [{"kind": "repeat", "t": t,
                   "msg": f"{t:.1f} 秒附近疑似中断后重说，自动返修未通过，请回听。"}]}
        delivery.publish_verified_json(str(directory), [(str(directory / "verify.json"), original)])
    return original, False
