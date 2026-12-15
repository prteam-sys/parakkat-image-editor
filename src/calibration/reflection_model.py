"""
Learning which black patches Sanal removes, so the tool can suggest, pick and in the end remove
the same kind next time without him doing it by hand every time.

What it learns from: every outline the tool showed (its measurements, and whether he removed it
or left it) and every black he pointed at himself (always removed). They are logged when a photo
is finished (app/feedback_log.py). Before it has seen any, it starts from the 43 outlines of
Sanal's 14 hand-edited photos (reflection_prior.py).

How it decides (small enough to read, no new dependency):
 * a logistic regression on the outline's measurements (width, area, how dark and neutral its
   core is, how much lit gold rings it, its shape, where on the piece it sits);
 * a memory per design: the same patch (same place, similar size) on the same design, removed
   last time, counts for more than anything the model says; one left last time, for less.

How far it is trusted is not a setting but a measurement: every decision Sanal made is replayed
in the order he made it, the tool predicting from what it had learned up to then. What it would
have got right at each level decides what is offered (see `evidence`):
 * suggest: outlines that look like the ones he removed are marked (always);
 * pick: those are picked for him in the pop-up (he can untick), offered once it would have been
   right 85% of the time over enough of his decisions;
 * auto: photos whose every outline is that sure are finished without waiting for his check,
   offered at 95%. The numbers are measured on his decisions only, never on the starting rows.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np

from . import reflection_prior

KEYS = reflection_prior.KEYS
_LOG = ("width", "area")  # measured as shares of the piece: take the log, they span orders of magnitude
_FILL = {"rel_dark": None, "elong": 0.5, "cx": 0.5, "cy": 0.5}  # logs from before 0.12 lack these


def design_of(file: str) -> str:
    """The design a photo is of: its name without the 'RAW ' prefix, the view number and ' edited'."""
    stem = Path(str(file)).stem
    stem = re.sub(r"^RAW[ _]", "", stem.strip(), flags=re.I)
    stem = re.sub(r"[ _]edited$", "", stem, flags=re.I)
    return re.sub(r"[_ ]\d+$", "", stem)


def _vec(f: dict) -> list[float]:
    out = []
    for k in KEYS:
        v = f.get(k)
        if v is None:
            v = f.get("core_L", 30.0) / 60.0 if k == "rel_dark" else _FILL.get(k, 0.0)
        out.append(math.log(max(float(v), 1e-4)) if k in _LOG else float(v))
    return out


def examples_from_logs(touchups: list[dict]) -> list[dict]:
    """One example per outline of a photo whose check was saved. Oldest first."""
    out = []
    for t in sorted((t for t in touchups if t.get("type") == "touchup" and t.get("saved", True)), key=lambda t: t.get("ts", 0)):
        design = design_of(t.get("file", ""))
        for m in t.get("marks", []):
            if "core_L" not in m:  # logged without measurements: nothing to learn from
                continue
            out.append({"design": design, "photo": t.get("file", ""), "f": {k: m.get(k) for k in KEYS},
                        "y": int(bool(m.get("fixed"))), "manual": bool(m.get("manual")), "user": True})
    return out


def prior_examples() -> list[dict]:
    return [{"design": d, "photo": d, "f": dict(zip(KEYS, v)), "y": y, "manual": False, "user": False}
            for d, y, v in reflection_prior.ROWS]


def fit(examples: list[dict], cfg: dict) -> dict | None:
    """Ridge-penalised logistic regression (Newton steps), user examples counting more than the
    starting rows. None when there is nothing to learn from (one class only)."""
    rc = cfg["learning"]["reflections"]
    if len({e["y"] for e in examples}) < 2:
        return None
    X = np.array([_vec(e["f"]) for e in examples])
    y = np.array([e["y"] for e in examples], float)
    w8 = np.array([rc["user_weight"] if e["user"] else rc["prior_weight"] for e in examples])
    mu, sd = X.mean(0), X.std(0) + 1e-6
    Z = np.c_[(X - mu) / sd, np.ones(len(X))]
    w = np.zeros(Z.shape[1])
    R = np.eye(len(w)) * rc["l2"]
    R[-1, -1] = 0
    for _ in range(30):
        p = 1 / (1 + np.exp(-np.clip(Z @ w, -30, 30)))
        g = Z.T @ (w8 * (p - y)) + R @ w
        H = (Z * (w8 * p * (1 - p))[:, None]).T @ Z + R + 1e-6 * np.eye(len(w))
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-6:
            break
    return {"mu": mu, "sd": sd, "w": w}


def _prob(model: dict | None, f: dict) -> float:
    if model is None:
        return 0.0
    z = np.append((np.array(_vec(f)) - model["mu"]) / model["sd"], 1.0)
    return float(1 / (1 + math.exp(-max(-30.0, min(30.0, float(z @ model["w"]))))))


def _memory(seen: list[dict], design: str, f: dict) -> tuple[str | None, float]:
    """What happened to the same patch on the same design before: ("removed" | "left" | None, distance)."""
    near = [(math.hypot(e["f"].get("cx", 0.5) - f.get("cx", 0.5), e["f"].get("cy", 0.5) - f.get("cy", 0.5)), e)
            for e in seen if e["design"] == design and e["user"] and design
            and 0.4 <= (f.get("area") or 1e-6) / max(e["f"].get("area") or 1e-6, 1e-6) <= 2.5]
    near = [(d, e) for d, e in near if d <= 0.08]
    if not near:
        return None, 1.0
    d, e = min(near, key=lambda t: t[0])
    return ("removed" if e["y"] else "left"), d


def predict(model: dict | None, seen: list[dict], design: str, f: dict) -> tuple[float, str]:
    """(chance it is one he removes, why). The design memory outranks the model."""
    p = _prob(model, f)
    mem, _ = _memory(seen, design, f)
    if mem == "removed":
        return max(p, 0.97), "You removed this same patch on this design before."
    if mem == "left":
        return min(p, 0.1), "You left this same patch on this design before."
    return p, "Looks like patches you removed before." if p >= 0.5 else ""


def replay(examples: list[dict], cfg: dict) -> list[tuple[float, int, bool, bool]]:
    """Predict each of his decisions from the ones before it (starting rows first), as the tool
    would have: [(p, removed, he_pointed_at_it, from_him)]. Refit as it goes, every few decisions."""
    seen, out, model, since = [], [], None, 99
    for e in examples:
        if since >= 4 and seen:
            model, since = fit(seen, cfg), 0
        p, _ = predict(model, seen, e["design"], e["f"])
        out.append((p, e["y"], e["manual"], e["user"]))
        seen.append(e)
        since += 1
    return out


def _gate(rows: list[tuple], th: float, g: dict) -> dict:
    """Of the outlines the tool itself showed (not those he pointed at) that it would have rated at
    least `th`, how many he removed; ready when enough of them, over enough photos, are right."""
    sel = [r for r in rows if r[3] and not r[2] and r[0] >= th]
    right = sum(r[1] for r in sel)
    prec = right / len(sel) if sel else None
    return {"p": th, "n": len(sel), "right": right, "precision": prec, "need": g["precision"], "min_n": g["min_n"],
            "ready": bool(sel) and len(sel) >= g["min_n"] and prec >= g["precision"]}


def evidence(touchups: list[dict], cfg: dict) -> dict:
    """What the tool has learned and how far it can be trusted, for the Learning tab and for
    deciding what is offered."""
    rc = cfg["learning"]["reflections"]
    user = examples_from_logs(touchups)
    rows = replay(prior_examples() + user, cfg)
    pick, auto = _gate(rows, rc["pick_p"], rc["gate_pick"]), _gate(rows, rc["auto_p"], rc["gate_auto"])
    mine = [r for r in rows if r[3]]
    pointed = sum(1 for e in user if e["manual"])
    caught = sum(1 for r in mine if r[2] and r[0] >= rc["suggest_p"])
    ev = {"photos": len({e["photo"] for e in user}), "outlines": len(user), "removed": sum(e["y"] for e in user),
          "pointed": pointed, "pointed_caught": caught, "pick": pick, "auto": auto, "mode": rc["mode"],
          "starting_rows": len(reflection_prior.ROWS)}
    ev["mode_now"] = mode_now(ev, cfg)
    return ev


def read_touchups(logs_dir: Path) -> list[dict]:
    """The Fix-reflections entries of the feedback log (a line cut short by a crash is skipped)."""
    f = Path(logs_dir) / "feedback_log.jsonl"
    out = []
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if '"touchup"' in line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    return out


def mode_now(ev: dict, cfg: dict) -> str:
    """The mode in force: the one chosen, or the highest below it that the measurements still earn."""
    want = cfg["learning"]["reflections"]["mode"]
    if want == "auto" and ev["auto"]["ready"]:
        return "auto"
    if want in ("pick", "auto") and ev["pick"]["ready"]:
        return "pick"
    return "suggest"


_cache: dict = {}


def current(logs_dir: Path, cfg: dict) -> dict:
    """{"model", "examples", "evidence", "mode"} from the starting rows and the log; refitted only
    when the log has grown or the settings changed."""
    log = Path(logs_dir) / "feedback_log.jsonl"
    key = (str(log), log.stat().st_size if log.exists() else 0, json.dumps(cfg["learning"]["reflections"], sort_keys=True))
    if _cache.get("key") != key:
        touch = read_touchups(logs_dir)
        ex = prior_examples() + examples_from_logs(touch)
        ev = evidence(touch, cfg)
        _cache.update(key=key, state={"model": fit(ex, cfg), "examples": ex, "evidence": ev, "mode": mode_now(ev, cfg)})
    return _cache["state"]


def score(found: list[dict], file: str, state: dict, cfg: dict) -> list[dict]:
    """For each outline the finder returned: {"p", "why", "likely", "pre"}; `pre` = picked for him in the pop-up."""
    rc = cfg["learning"]["reflections"]
    design = design_of(file)
    out = []
    for fd in found:
        p, why = predict(state["model"], state["examples"], design, fd["features"])
        out.append({"p": round(p, 2), "why": why, "likely": p >= rc["suggest_p"],
                    "pre": state["mode"] in ("pick", "auto") and p >= rc["pick_p"]})
    return out
