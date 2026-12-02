#!/usr/bin/env python3
"""hookscope - find the hooks and content patterns that perform *stably*, not just virally.

Most posts perform near an account's own baseline and a few flukes carry the averages, so
"top posts by views" is a poor guide. hookscope instead measures every post against its own
account's baseline (lift), tags each post with hook/format/caption patterns, and asks of each
pattern: does it beat baseline reliably, across time, across accounts, without depending on a
few outliers, and does it still hold on later data it never saw?

Standard library only. Works on a CSV you provide or on public business/creator accounts via
Instagram's official Business Discovery API (see `fetch`).
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

__version__ = "0.1.0"

# --------------------------------------------------------------------------- data model


@dataclass
class Post:
    account: str
    post_id: str
    ts: datetime
    fmt: str
    duration: float | None
    caption: str
    hook_text: str
    metrics: dict
    hook: str = ""
    labels: set = field(default_factory=set)
    value: float | None = None
    lift: float | None = None


@dataclass
class Config:
    min_n: int = 30          # posts needed before a pattern gets a verdict
    min_bin: int = 5         # posts needed in a time window for it to count
    windows: int = 4         # equal-time windows across the dataset
    min_windows: int = 3     # windows that must be evaluable for STABLE
    min_accounts: int = 3    # accounts needed (when the data has that many) for STABLE
    boot: int = 300          # bootstrap resamples
    seed: int = 7
    hit: float = 1.5         # a "hit" is a post at >= 1.5x its account baseline
    top_share_max: float = 0.45   # max share of a pattern's total lift held by its top 10% of posts
    win_prob_min: float = 0.55    # P(pattern post beats a non-pattern post)


def parse_ts(s: str) -> datetime:
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"(.*[+-]\d{2})(\d{2})$", s)  # Graph API style +0000
    if m:
        s = m.group(1) + ":" + m.group(2)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = datetime.strptime(s[:10], "%Y-%m-%d")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _num(x) -> float | None:
    if x is None:
        return None
    s = str(x).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_posts(path: str) -> list[Post]:
    posts: list[Post] = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        cols = {(c or "").strip().lower() for c in (reader.fieldnames or [])}
        missing = {"account", "timestamp"} - cols
        if missing:
            raise SystemExit(f"error: CSV is missing required column(s): {', '.join(sorted(missing))}")
        for i, raw in enumerate(reader, start=2):
            r = {(k or "").strip().lower(): v for k, v in raw.items()}
            try:
                ts = parse_ts(r["timestamp"])
            except Exception:
                print(f"warning: row {i}: unreadable timestamp, skipped", file=sys.stderr)
                continue
            metrics = {k: _num(r.get(k)) for k in ("views", "likes", "comments", "shares", "saves")}
            posts.append(Post(
                account=(r.get("account") or "").strip(),
                post_id=(r.get("post_id") or r.get("url") or str(i)).strip(),
                ts=ts,
                fmt=(r.get("format") or "post").strip().lower(),
                duration=_num(r.get("duration_sec")),
                caption=r.get("caption") or "",
                hook_text=(r.get("hook_text") or "").strip(),
                metrics=metrics,
            ))
    return posts


# --------------------------------------------------------------------------- hook extraction

_NUM = r"(?:\d+\+?|one|two|three|four|five|six|seven|eight|nine|ten)"
_RULES_SRC = {
    "numbered_promise": (
        rf"\b{_NUM}\s+(?:\w+\s+){{0,2}}(?:things|ways|tips|mistakes|reasons|hacks|steps|rules|signs|secrets|"
        r"places|tools|ideas|lessons|myths|habits|apps|foods|spots|cheez(?:ein)?|tarike|galtiyan|baatein)\b"
    ),
    "specific_number": (
        r"(?:\d[\d,.]*\s*(?:%|k\b|x\b|days?|weeks?|months?|years?|times|hours?|lakh|crore|cr\b)|[₹$€£]\s?\d)"
    ),
    "curiosity_gap": (
        r"(?:nobody|no one|never)\s+(?:tells?|told|talks?|knows?|shows?)|here'?s why|the (?:real )?reason|"
        r"the (?:hidden |real )?(?:secret|truth)|what happens (?:when|if)|you won'?t believe|this is why|"
        r"i wish i (?:knew|had known)|\bwait for it\b|koi nahi batata|raaz|kya hota hai jab"
    ),
    "contrarian": (
        r"\bstop\b|don'?t\b|\bdo not\b|you'?re doing .{0,30}wrong|\bmyth\b|overrated|unpopular opinion|"
        r"\bis a lie\b|\bwrong\b|\bactually\b|galat|band karo|mat karo"
    ),
    "story_open": (
        r"^(?:so\s+)?(?:i|we)\s+(?:was|were|just|once|never|used to|had|got|did|went|tried)\b|"
        r"^(?:yesterday|last (?:week|month|night|year)|this happened|when i|my (?:first|worst|best)|"
        r"story time|kal|ek din|pichle)\b"
    ),
    "pov": r"^\s*pov\b",
    "direct_callout": (
        r"^(?:if you(?:'re| are)|attention|hey\b|calling all|for (?:anyone|every)|to (?:every|all)|"
        r"agar aap|aap bhi|dear\b)|\bfor (?:hotel|restaurant|cafe|business) owners\b"
    ),
    "pain_point": r"tired of|struggling|sick of|fed up|frustrated|still (?:using|doing|paying|struggling)|pareshan|thak gaye",
    "proof_result": (
        r"\bi (?:made|lost|gained|grew|got|earned|saved|booked|sold)\b|before (?:and|&) after|"
        r"\bresults?\b|case study|\bfrom .{1,25} to .{1,25}"
    ),
    "question": r"\?|^(?:kya|kyu|kyun|kaise|kab|kaun)\b",
}
HOOK_RULES = {k: re.compile(v, re.I) for k, v in _RULES_SRC.items()}

_HINGLISH = {
    "hai", "hain", "nahi", "nahin", "aap", "aapka", "aapki", "kya", "kaise", "kyun", "kyu", "mein", "ko",
    "ka", "ki", "ke", "bhi", "toh", "yeh", "ye", "wala", "wali", "hota", "karo", "kar", "raha", "rahi",
    "sab", "bahut", "accha", "jo", "har", "ho", "tha", "thi", "kal", "aaj", "ek",
}
_CTA_SEND = re.compile(r"send (?:this )?to|share (?:this )?with|tag (?:a|someone)|bhej|share kar", re.I)
_CTA_SAVE = re.compile(r"\bsave (?:this|it|for)|save kar", re.I)


def extract_hook(caption: str, hook_text: str = "", max_words: int = 25) -> str:
    """The hook is the supplied hook_text, else the first sentence of the caption's first line."""
    src = (hook_text or "").strip()
    if not src:
        for line in (caption or "").splitlines():
            if line.strip():
                src = line.strip()
                break
    first = re.split(r"(?<=[.!?।])\s+", src, maxsplit=1)[0]
    return " ".join(first.split()[:max_words])


def classify_hook(hook: str) -> list[str]:
    return [name for name, rx in HOOK_RULES.items() if rx.search(hook)]


def label_post(p: Post) -> None:
    p.hook = extract_hook(p.caption, p.hook_text)
    types = classify_hook(p.hook)
    labels = {f"hook:{t}" for t in types} or {"hook:none"}
    labels.add(f"format:{p.fmt}")
    hw = len(p.hook.split())
    labels.add("hook_len:<=6w" if hw <= 6 else "hook_len:7-12w" if hw <= 12 else "hook_len:13+w")
    if p.duration:
        d = p.duration
        bucket = "<15s" if d < 15 else "15-30s" if d < 30 else "30-45s" if d < 45 else "45-60s" if d < 60 else "60-90s" if d < 90 else "90s+"
        labels.add(f"duration:{bucket}")
    clen = len(p.caption)
    labels.add("caption:<=20c" if clen <= 20 else "caption:21-100c" if clen <= 100 else "caption:101-300c" if clen <= 300 else "caption:300c+")
    if _CTA_SEND.search(p.caption):
        labels.add("cta:send")
    if _CTA_SAVE.search(p.caption):
        labels.add("cta:save")
    h = p.ts.hour
    labels.add("daypart:" + ("morning" if 5 <= h < 12 else "afternoon" if 12 <= h < 17 else "evening" if 17 <= h < 22 else "night"))
    labels.add("weekday:" + p.ts.strftime("%a"))
    words = set(re.findall(r"[a-z]+", (p.hook + " " + p.caption[:200]).lower()))
    if re.search(r"[ऀ-ॿ]", p.hook + p.caption[:200]):
        labels.add("lang:devanagari")
    elif len(words & _HINGLISH) >= 2:
        labels.add("lang:hinglish")
    p.labels = labels


# --------------------------------------------------------------------------- baselines and lift


def post_metric(p: Post, metric: str) -> float | None:
    m = p.metrics
    if metric == "views":
        return m.get("views")
    if metric == "sends":
        return m.get("shares")
    vals = [m.get(k) for k in ("likes", "comments", "shares", "saves") if m.get(k) is not None]
    return float(sum(vals)) if vals else None


def pick_metric(posts: list[Post], requested: str) -> str:
    if requested != "auto":
        return requested
    with_views = sum(1 for p in posts if p.metrics.get("views") is not None)
    return "views" if posts and with_views >= 0.5 * len(posts) else "engagement"


def compute_lifts(posts: list[Post], metric: str, min_base: int = 5) -> None:
    """lift = value / median of the *other* posts from the same account and format."""
    groups: dict[tuple, list[Post]] = defaultdict(list)
    for p in posts:
        p.value = post_metric(p, metric)
        p.lift = None
        if p.value is not None and p.value >= 0:
            groups[(p.account, p.fmt)].append(p)
    for ps in groups.values():
        if len(ps) < min_base + 1:
            continue
        vals = sorted(x.value for x in ps)
        for p in ps:
            rest = list(vals)
            rest.remove(p.value)
            base = statistics.median(rest)
            if base > 0:
                p.lift = p.value / base


def prepare(posts: list[Post], metric: str) -> str:
    used = pick_metric(posts, metric)
    for p in posts:
        label_post(p)
    compute_lifts(posts, used)
    return used


# --------------------------------------------------------------------------- statistics


def average_ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        r = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    return ranks


def boot_ci(vals: list[float], b: int, rng: random.Random, lo: int = 5, hi: int = 95):
    if len(vals) > 1000:
        vals = rng.sample(vals, 1000)
    n = len(vals)
    meds = []
    for _ in range(b):
        s = sorted(vals[rng.randrange(n)] for _ in range(n))
        meds.append(s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)
    meds.sort()
    return meds[int(b * lo / 100)], meds[min(b - 1, int(b * hi / 100))]


def _bin_index(t: float, t0: float, span: float, k: int) -> int:
    return 0 if span <= 0 else min(k - 1, int((t - t0) / span * k))


def verdict_for(r: dict, cfg: Config, n_accounts: int) -> str:
    if r["n"] < cfg.min_n:
        return "INSUFFICIENT"
    lo, hi = r["ci_low"], r["ci_high"]
    need_acc = n_accounts >= cfg.min_accounts
    ok_acc = (not need_acc) or (r["accounts_eval"] >= cfg.min_accounts and (r["account_consistency"] or 0) >= 0.6)
    if (
        lo is not None and lo > 1
        and r["win_prob"] >= cfg.win_prob_min
        and r["windows_eval"] >= cfg.min_windows
        and (r["window_consistency"] or 0) >= 0.75
        and r["top10_share"] <= cfg.top_share_max
        and ok_acc
    ):
        return "STABLE"
    if hi is not None and hi < 1 and r["win_prob"] <= 0.45:
        return "AVOID"
    if r["mean"] >= 1.3 and ((lo is not None and lo <= 1) or r["top10_share"] > cfg.top_share_max):
        return "SPIKY"
    return "NEUTRAL"


def study(posts: list[Post], cfg: Config) -> tuple[list[dict], dict]:
    scored = [p for p in posts if p.lift is not None]
    n_total = len(scored)
    meta = {"posts": n_total, "accounts": len({p.account for p in scored})}
    if n_total == 0:
        return [], meta
    lifts = [p.lift for p in scored]
    ranks = average_ranks(lifts)
    stamps = [p.ts.timestamp() for p in scored]
    t0 = min(stamps)
    span = max(stamps) - t0
    idx_by: dict[str, list[int]] = defaultdict(list)
    for i, p in enumerate(scored):
        for lab in p.labels:
            idx_by[lab].append(i)
    rng = random.Random(cfg.seed)
    out = []
    for label, idx in sorted(idx_by.items()):
        n = len(idx)
        if n == n_total:
            continue
        vals = [lifts[i] for i in idx]
        total = sum(vals)
        k = max(1, math.ceil(0.1 * n))
        ci = boot_ci(vals, cfg.boot, rng) if n >= 10 else (None, None)
        bins: dict[int, list[float]] = defaultdict(list)
        accts: dict[str, list[float]] = defaultdict(list)
        for i in idx:
            bins[_bin_index(stamps[i], t0, span, cfg.windows)].append(lifts[i])
            accts[scored[i].account].append(lifts[i])
        w_meds = [statistics.median(v) for v in bins.values() if len(v) >= cfg.min_bin]
        a_meds = [statistics.median(v) for v in accts.values() if len(v) >= 3]
        r1 = sum(ranks[i] for i in idx)
        r = {
            "pattern": label,
            "n": n,
            "accounts": len(accts),
            "median": statistics.median(vals),
            "mean": statistics.fmean(vals),
            "hit_rate": sum(v >= cfg.hit for v in vals) / n,
            "ci_low": ci[0],
            "ci_high": ci[1],
            "win_prob": (r1 - n * (n + 1) / 2) / (n * (n_total - n)),
            "top10_share": (sum(sorted(vals, reverse=True)[:k]) / total) if total > 0 else 0.0,
            "windows_eval": len(w_meds),
            "windows_positive": sum(m > 1 for m in w_meds),
            "window_consistency": (sum(m > 1 for m in w_meds) / len(w_meds)) if w_meds else None,
            "accounts_eval": len(a_meds),
            "accounts_positive": sum(m > 1 for m in a_meds),
            "account_consistency": (sum(m > 1 for m in a_meds) / len(a_meds)) if a_meds else None,
        }
        r["verdict"] = verdict_for(r, cfg, meta["accounts"])
        out.append(r)
    return out, meta


def validate(posts: list[Post], cfg: Config, split: float = 0.7) -> dict:
    """Discover on the earlier part of the timeline, then check on later data the study never saw."""
    scored = sorted((p for p in posts if p.lift is not None), key=lambda p: p.ts)
    need = 4 * cfg.min_n
    if len(scored) < need:
        raise SystemExit(f"error: need at least {need} scored posts for a time hold-out, found {len(scored)}")
    cut = int(len(scored) * split)
    train, hold = scored[:cut], scored[cut:]
    tr, _ = study(train, cfg)
    ho, _ = study(hold, replace(cfg, min_n=10))
    hold_map = {r["pattern"]: r for r in ho}

    def check(r):
        h = hold_map.get(r["pattern"])
        if not h or h["n"] < 10:
            return {"pattern": r["pattern"], "train_median": r["median"], "train_n": r["n"], "holds": None,
                    "hold_n": h["n"] if h else 0, "hold_median": None, "hold_win_prob": None}
        return {"pattern": r["pattern"], "train_median": r["median"], "train_n": r["n"],
                "hold_n": h["n"], "hold_median": h["median"], "hold_win_prob": h["win_prob"],
                "holds": bool(h["median"] > 1.0 and h["win_prob"] >= 0.52)}

    stable = [check(r) for r in tr if r["verdict"] == "STABLE"]
    naive_pool = [r for r in tr if r["n"] >= cfg.min_n and r["verdict"] != "STABLE" and r["pattern"].startswith("hook:")]
    naive = [check(r) for r in sorted(naive_pool, key=lambda r: -r["mean"])[:5]]

    def rate(rows):
        known = [x for x in rows if x["holds"] is not None]
        return (sum(x["holds"] for x in known), len(known))

    return {"train_posts": len(train), "hold_posts": len(hold), "stable": stable, "naive_top_by_mean": naive,
            "stable_held": rate(stable), "naive_held": rate(naive)}


# --------------------------------------------------------------------------- hook bank / audit


def normalize_hook(h: str) -> str:
    h = h.lower()
    h = re.sub(r"[@#]\w+", "", h)
    return re.sub(r"\d[\d,.]*", "{n}", h).strip()


def opener(hook: str, k: int = 3) -> str:
    toks = re.findall(r"[a-zऀ-ॿ']+|\{n\}", normalize_hook(hook))
    return " ".join(toks[:k])


def hook_bank(posts: list[Post], top: int = 15, min_lift: float = 1.5):
    scored = [p for p in posts if p.lift is not None and p.hook]
    best = sorted((p for p in scored if p.lift >= min_lift), key=lambda p: -p.lift)[:top]
    groups: dict[str, list[Post]] = defaultdict(list)
    for p in scored:
        groups[opener(p.hook)].append(p)
    rows = []
    for op, ps in groups.items():
        if not op or len(ps) < 3 or len({p.account for p in ps}) < 2:
            continue
        ls = [p.lift for p in ps]
        rows.append({"opener": op, "n": len(ps), "accounts": len({p.account for p in ps}),
                     "median": statistics.median(ls), "hit_rate": sum(v >= 1.5 for v in ls) / len(ls)})
    rows.sort(key=lambda r: -r["median"])
    return best, rows


def audit(posts: list[Post], account: str, cfg: Config) -> dict:
    mine = [p for p in posts if p.account == account]
    if not mine:
        known = ", ".join(sorted({p.account for p in posts})[:8])
        raise SystemExit(f"error: account '{account}' not found. Accounts in file: {known}")
    peers = [p for p in posts if p.account != account]
    peer_scored = [p for p in peers if p.lift is not None]
    if len({p.account for p in peer_scored}) >= cfg.min_accounts and len(peer_scored) >= 2 * cfg.min_n:
        basis, basis_name = peers, "peer accounts"
    else:
        basis, basis_name = posts, "all accounts in the file (too few peers to hold yours out)"
    results, _ = study(basis, cfg)
    basis_scored = [p for p in basis if p.lift is not None]

    def share(label, ps):
        return (sum(1 for p in ps if label in p.labels) / len(ps)) if ps else 0.0

    recs = []
    for r in results:
        if r["verdict"] == "STABLE":
            m, b = share(r["pattern"], mine), share(r["pattern"], basis_scored)
            if b - m >= 0.10:
                recs.append(f"Use more: {r['pattern']} is stable (median {r['median']:.2f}x) but only {m:.0%} of your posts use it vs {b:.0%} in {basis_name}.")
        elif r["verdict"] == "AVOID":
            m = share(r["pattern"], mine)
            if m >= 0.20:
                recs.append(f"Use less: {r['pattern']} reliably under-performs (median {r['median']:.2f}x) and is in {m:.0%} of your posts.")
    no_hook = share("hook:none", mine)
    if no_hook >= 0.40:
        recs.append(f"{no_hook:.0%} of your posts open with no recognisable hook pattern. Review those first lines.")
    ts = sorted(p.ts for p in mine)
    gaps = [(b - a).total_seconds() / 86400 for a, b in zip(ts, ts[1:])]
    longest = max(gaps) if gaps else 0.0
    if longest >= 14:
        recs.append(f"Longest silence between posts was {longest:.0f} days. Steady cadence protects your baseline.")
    own = sorted((p for p in mine if p.lift is not None), key=lambda p: -p.lift)
    mix = Counter(l for p in mine for l in p.labels if l.startswith("hook:"))
    weeks = max(1.0, (ts[-1] - ts[0]).total_seconds() / 604800) if len(ts) > 1 else 1.0
    return {
        "account": account, "posts": len(mine), "basis": basis_name,
        "hook_mix": {k: v / len(mine) for k, v in mix.most_common()},
        "cadence": {"posts_per_week": len(mine) / weeks, "median_gap_days": statistics.median(gaps) if gaps else None, "longest_gap_days": longest},
        "format_mix": dict(Counter(p.fmt for p in mine)),
        "best": [{"hook": p.hook, "lift": p.lift} for p in own[:5]],
        "worst": [{"hook": p.hook, "lift": p.lift} for p in own[-5:][::-1]],
        "recommendations": recs,
        "stable_patterns_used": {r["pattern"]: share(r["pattern"], mine) for r in results if r["verdict"] == "STABLE"},
    }


# --------------------------------------------------------------------------- rendering


def render_study(results: list[dict], meta: dict, metric: str, top: int = 12) -> str:
    L = [
        f"Posts analysed: {meta['posts']}   Accounts: {meta['accounts']}   Metric: {metric}   "
        "Baseline: each account+format's own median (leave-one-out)",
        "Lift 1.00x = that account's typical post. Verdict thresholds are heuristics; see README.",
    ]
    head = f"  {'pattern':<26}{'n':>5}{'accts':>6}{'median':>8}  {'90% CI':<13}{'win%':>5}{'hit%':>6}{'windows':>8}{'accts+':>8}{'top10%':>8}"
    for verdict, title in (
        ("STABLE", "STABLE: beats each account's own baseline across time and accounts"),
        ("SPIKY", "SPIKY: good average, but carried by a few outliers (don't plan around these)"),
        ("AVOID", "AVOID: reliably below baseline"),
    ):
        rows = [r for r in results if r["verdict"] == verdict]
        rows.sort(key=lambda r: r["median"] if verdict == "AVOID" else -r["median"])
        L += ["", f"{title}  [{len(rows)}]"]
        if not rows:
            L.append("  none")
            continue
        L.append(head)
        for r in rows[:top]:
            ci = f"[{r['ci_low']:.2f}-{r['ci_high']:.2f}]" if r["ci_low"] is not None else "n/a"
            w = f"{r['windows_positive']}/{r['windows_eval']}"
            a = f"{r['accounts_positive']}/{r['accounts_eval']}"
            L.append(f"  {r['pattern']:<26}{r['n']:>5}{r['accounts']:>6}{r['median']:>7.2f}x  {ci:<13}{r['win_prob']:>5.0%}{r['hit_rate']:>6.0%}{w:>8}{a:>8}{r['top10_share']:>8.0%}")
    c = Counter(r["verdict"] for r in results)
    L += ["", f"Neutral: {c['NEUTRAL']}   Not enough data: {c['INSUFFICIENT']}   (patterns tested: {len(results)}; "
          "with many tests some false positives are expected, so run `validate`.)"]
    return "\n".join(L)


def render_validate(v: dict) -> str:
    L = [f"Hold-out test: discovered on the earliest {v['train_posts']} posts, checked on the latest {v['hold_posts']} (never seen).", ""]

    def block(title, rows, rate):
        held, known = rate
        L.append(f"{title}: {held}/{known} held up" if known else f"{title}: nothing to check")
        for x in rows:
            mark = "HELD " if x["holds"] else ("FAILED" if x["holds"] is False else "no data")
            hm = f"{x['hold_median']:.2f}x" if x["hold_median"] is not None else "n/a"
            L.append(f"  {mark:<7}{x['pattern']:<26} train {x['train_median']:.2f}x (n={x['train_n']})  ->  later {hm} (n={x['hold_n']})")
        L.append("")

    block("Patterns the engine called STABLE", v["stable"], v["stable_held"])
    block("Naive picks (top hook types by raw average lift)", v["naive_top_by_mean"], v["naive_held"])
    return "\n".join(L).rstrip()


def render_hooks(best: list[Post], rows: list[dict]) -> str:
    L = ["Top hooks by lift (each is one account's own outperformer, so treat as inspiration, not proof):"]
    for p in best:
        types = ",".join(sorted(t[5:] for t in p.labels if t.startswith("hook:"))) or "none"
        L.append(f"  {p.lift:>5.1f}x  [{types}]  {p.account}: {p.hook}")
    L += ["", "Hook openers used by 2+ accounts (n>=3), ranked by median lift. Confirm with `study` before relying on them:"]
    if not rows:
        L.append("  none yet (need more posts)")
    for r in rows[:15]:
        L.append(f"  {r['median']:>5.2f}x  n={r['n']:<3} accts={r['accounts']:<2} hit%={r['hit_rate']:.0%}  \"{r['opener']} ...\"")
    return "\n".join(L)


def render_audit(a: dict) -> str:
    L = [f"Audit: {a['account']}  ({a['posts']} posts, compared with {a['basis']})", ""]
    L.append("Hook mix: " + (", ".join(f"{k[5:]} {v:.0%}" for k, v in a["hook_mix"].items()) or "n/a"))
    c = a["cadence"]
    gap = f"{c['median_gap_days']:.1f}" if c["median_gap_days"] is not None else "n/a"
    L.append(f"Cadence: {c['posts_per_week']:.1f} posts/week, median gap {gap} days, longest gap {c['longest_gap_days']:.0f} days")
    L.append("Formats: " + ", ".join(f"{k} {v}" for k, v in a["format_mix"].items()))
    if a["stable_patterns_used"]:
        L.append("Your use of stable patterns: " + ", ".join(f"{k} {v:.0%}" for k, v in a["stable_patterns_used"].items()))
    L += ["", "Recommendations"]
    L += [f"  - {r}" for r in a["recommendations"]] or ["  - none triggered"]
    L += ["", "Your best posts by lift"] + [f"  {x['lift']:.1f}x  {x['hook']}" for x in a["best"]]
    L += ["", "Your weakest posts by lift"] + [f"  {x['lift']:.1f}x  {x['hook']}" for x in a["worst"]]
    return "\n".join(L)


# --------------------------------------------------------------------------- synthetic demo data

_DEMO_HOOKS = {
    "numbered_promise": ["3 mistakes killing your reach", "5 ways to fill rooms midweek", "7 tips for better guest reviews",
                         "4 steps to a stronger menu", "5 cheezein jo har cafe owner ko jaanni chahiye"],
    "contrarian": ["Stop posting every day", "Hotel photos are overrated", "Unpopular opinion: discounts kill your brand",
                   "Yeh tareeka galat hai"],
    "pain_point": ["Tired of empty tables on weekdays", "Struggling to get bookings from Instagram",
                   "Sick of slow replies from guests", "Pareshan ho kya khali tables se"],
    "story_open": ["So I tried posting at 6am for a month", "Yesterday a guest left us a note", "Last week our chef broke a rule",
                   "Kal ek guest ne kuch bola", "When I opened my first cafe"],
    "question": ["Why do guests skip your reels?", "Do you know your best posting time?", "Kya aapka menu bik raha hai?",
                 "How many reels did you post this month?"],
    "curiosity_gap": ["Nobody tells you this about hotel reviews", "Here's why your reach dropped",
                      "The real reason guests book elsewhere", "This is why menus fail", "Koi nahi batata yeh raaz"],
    "none": ["New menu is live at the cafe", "Weekend at the lake", "Our rooms, our view", "Sunday vibes", "Aaj ka special"],
}
_DEMO_MIX = [("numbered_promise", .14), ("contrarian", .12), ("pain_point", .10), ("story_open", .12),
             ("question", .14), ("curiosity_gap", .12), ("none", .26)]
_DEMO_BODY = ["Link in bio.", "Full details in the comments.", "Book your table today.", "Rooms are filling up."]
_DEMO_CTA = ["", "", "Save this for later.", "Send this to a friend who runs a cafe."]


def _planted_effect(kind: str, t_frac: float, rng: random.Random) -> float:
    if kind == "numbered_promise":
        return 1.25                                   # truly stable lift
    if kind == "contrarian":
        return 8.0 if rng.random() < 0.06 else 0.94   # spiky: rare big wins, otherwise slightly below normal
    if kind == "pain_point":
        return 1.5 if t_frac < 0.4 else 0.85          # decays: worked early, not later
    if kind == "story_open":
        return 0.8                                    # reliably below baseline
    if kind == "curiosity_gap":
        return 1.12                                   # mild stable lift
    return 1.0


def make_demo(path: str, seed: int = 11, accounts: int = 12, posts_per_account: int = 60) -> None:
    rng = random.Random(seed)
    end = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    days = 240
    kinds, weights = zip(*_DEMO_MIX)
    rows = []
    for a in range(accounts):
        base = math.exp(rng.uniform(math.log(3000), math.log(120000)))
        for i in range(posts_per_account):
            t_frac = i / posts_per_account
            ts = end - timedelta(days=days * (1 - t_frac) - rng.uniform(0, 3), hours=rng.uniform(0, 12))
            kind = rng.choices(kinds, weights)[0]
            hook = rng.choice(_DEMO_HOOKS[kind])
            body = f"{rng.choice(_DEMO_BODY)} {rng.choice(_DEMO_CTA)}".strip()
            is_reel = rng.random() < 0.85
            views = base * _planted_effect(kind, t_frac, rng) * math.exp(rng.gauss(0, 0.55))
            rows.append({
                "account": f"demo_account_{a + 1:02d}", "post_id": f"d{a}-{i}", "url": "", "timestamp": ts.isoformat(),
                "format": "reel" if is_reel else "carousel", "duration_sec": rng.choice([18, 24, 33, 41, 52, 58, 75]) if is_reel else "",
                "caption": f"{hook}\n\n{body}", "hook_text": "",
                "views": round(views) if is_reel else "", "likes": round(views * 0.03 * math.exp(rng.gauss(0, .2))),
                "comments": round(views * 0.002 * math.exp(rng.gauss(0, .3))), "shares": round(views * 0.008 * math.exp(rng.gauss(0, .3))),
                "saves": round(views * 0.006 * math.exp(rng.gauss(0, .3))),
            })
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


# --------------------------------------------------------------------------- official API fetch

GRAPH_FIELDS = "id,caption,comments_count,like_count,media_product_type,media_type,permalink,timestamp,view_count"
CSV_COLUMNS = ["account", "post_id", "url", "timestamp", "format", "duration_sec", "caption", "hook_text",
               "views", "likes", "comments", "shares", "saves"]


def map_media(account: str, m: dict) -> dict:
    if m.get("media_product_type") == "REELS":
        fmt = "reel"
    else:
        fmt = {"CAROUSEL_ALBUM": "carousel", "IMAGE": "image", "VIDEO": "video"}.get(m.get("media_type"), "other")
    return {"account": account, "post_id": m.get("id", ""), "url": m.get("permalink", ""), "timestamp": m.get("timestamp", ""),
            "format": fmt, "duration_sec": "", "caption": m.get("caption", ""), "hook_text": "",
            "views": m.get("view_count", ""), "likes": m.get("like_count", ""), "comments": m.get("comments_count", ""),
            "shares": "", "saves": ""}


def fetch_account(ig_user_id: str, username: str, token: str, limit: int = 100, version: str = "v25.0",
                  opener=urllib.request.urlopen, pause: float = 0.5) -> list[dict]:
    """Public media for one Business/Creator account via Instagram's official Business Discovery endpoint.
    Returns caption, timestamp and public like/comment/view counts. It cannot return reach, saves, sends or retention."""
    rows: list[dict] = []
    after = ""
    while len(rows) < limit:
        page = min(50, limit - len(rows))
        cursor = f".after({after})" if after else ""
        fields = f"business_discovery.username({username}){{media{cursor}.limit({page}){{{GRAPH_FIELDS}}}}}"
        url = f"https://graph.facebook.com/{version}/{ig_user_id}?" + urllib.parse.urlencode({"fields": fields, "access_token": token})
        try:
            with opener(url, timeout=30) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                msg = json.load(e).get("error", {}).get("message", "")
            except Exception:
                msg = ""
            raise SystemExit(f"error: Graph API returned HTTP {e.code} for @{username}: {msg}")
        media = data.get("business_discovery", {}).get("media", {})
        rows += [map_media(username, m) for m in media.get("data", [])]
        paging = media.get("paging", {})
        after = paging.get("cursors", {}).get("after", "") if "next" in paging else ""
        if not after or not media.get("data"):
            break
        time.sleep(pause)
    return rows[:limit]


# --------------------------------------------------------------------------- CLI


def _load(args):
    posts = load_posts(args.csv)
    if not posts:
        raise SystemExit("error: no usable rows in CSV")
    metric = prepare(posts, args.metric)
    cfg = Config(min_n=args.min_n, windows=args.windows, min_accounts=args.min_accounts)
    scored = sum(1 for p in posts if p.lift is not None)
    if scored == 0:
        raise SystemExit(f"error: no posts could be scored on metric '{metric}'. Each account+format needs 6+ posts with that metric.")
    return posts, metric, cfg


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hookscope", description="Find hook and content patterns that perform stably, not just virally.")
    ap.add_argument("--version", action="version", version=f"hookscope {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("csv", help="posts CSV (see README for columns)")
        p.add_argument("--metric", choices=["auto", "views", "engagement", "sends"], default="auto")
        p.add_argument("--min-n", type=int, default=30, help="posts needed before a pattern gets a verdict")
        p.add_argument("--windows", type=int, default=4, help="time windows for the consistency check")
        p.add_argument("--min-accounts", type=int, default=3)
        p.add_argument("--json", action="store_true", help="machine-readable output")

    common(sub.add_parser("study", help="which patterns are stable, spiky or reliably weak"))
    common(sub.add_parser("validate", help="discover on early data, test on later unseen data"))
    h = sub.add_parser("hooks", help="hook extractor: top hooks and recurring openers")
    common(h)
    h.add_argument("--top", type=int, default=15)
    h.add_argument("--min-lift", type=float, default=1.5)
    a = sub.add_parser("audit", help="audit one account against stable patterns")
    common(a)
    a.add_argument("--account", required=True)
    d = sub.add_parser("demo", help="write SYNTHETIC sample data with known planted patterns")
    d.add_argument("--out", default="demo_posts.csv")
    d.add_argument("--seed", type=int, default=11)
    f = sub.add_parser("fetch", help="download public posts via Instagram's official Business Discovery API")
    f.add_argument("--ig-user-id", required=True, help="YOUR Instagram professional account ID (the app user)")
    f.add_argument("--accounts", required=True, help="comma-separated public Business/Creator usernames")
    f.add_argument("--token-env", default="IG_ACCESS_TOKEN", help="env var that holds the access token (never pass tokens on the command line)")
    f.add_argument("--limit", type=int, default=100, help="posts per account")
    f.add_argument("--out", default="posts.csv")
    args = ap.parse_args(argv)

    if args.cmd == "demo":
        make_demo(args.out, args.seed)
        print(f"Wrote SYNTHETIC data to {args.out}. These are invented numbers with planted patterns, not real findings.")
        print(f"Try: hookscope study {args.out}   |   hookscope validate {args.out}   |   hookscope audit {args.out} --account demo_account_01")
        return 0

    if args.cmd == "fetch":
        token = os.environ.get(args.token_env, "")
        if not token:
            raise SystemExit(f"error: set the {args.token_env} environment variable to your access token")
        rows = []
        for u in [x.strip().lstrip("@") for x in args.accounts.split(",") if x.strip()]:
            got = fetch_account(args.ig_user_id, u, token, args.limit)
            print(f"@{u}: {len(got)} posts", file=sys.stderr)
            rows += got
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
            w.writeheader()
            w.writerows(rows)
        print(f"Wrote {len(rows)} posts to {args.out}")
        return 0

    posts, metric, cfg = _load(args)
    if args.cmd == "study":
        results, meta = study(posts, cfg)
        print(json.dumps({"meta": meta, "metric": metric, "patterns": results}, indent=2) if args.json else render_study(results, meta, metric))
    elif args.cmd == "validate":
        v = validate(posts, cfg)
        print(json.dumps(v, indent=2) if args.json else render_validate(v))
    elif args.cmd == "hooks":
        best, rows = hook_bank(posts, args.top, args.min_lift)
        if args.json:
            print(json.dumps({"best": [{"account": p.account, "hook": p.hook, "lift": p.lift, "labels": sorted(p.labels)} for p in best], "openers": rows}, indent=2))
        else:
            print(render_hooks(best, rows))
    elif args.cmd == "audit":
        res = audit(posts, args.account, cfg)
        print(json.dumps(res, indent=2) if args.json else render_audit(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
