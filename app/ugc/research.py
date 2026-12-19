"""Offline import of a library JSON export. No original post text is retained."""

import argparse
import json
import math
import re
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select, text

from app.config import get_settings
from app.db import get_factory
from app.media_library.intake import digest_json

from .models import HookMetric, HookReference, ResearchPattern

# Editorial classification by meaning, independent of dataset row numbers.
ANGLES = {
    "discovery": "Hidden detail|Detail first|Personal reveal|Collection reveal",
    "social-proof": "Audience request",
    "curiosity": "Quick lesson|Guessing game|Cold open|Process walkthrough|Unexpected response",
    "confession": "Origin story|First impression",
    "frustration": "Compounding friction",
    "comparison": "Side by side|Spot the difference|Choice guide|Themed pairing",
    "myth": "Assumption check",
    "identity": "Audience callout|Scenario sketch",
    "before-after": "POV transformation|Measured outcome|Habit switch",
    "aspiration": "Progress series|Routine breakdown|Silent delight",
    "insider": "Ritual reminder",
    "humor": "Comic mismatch|Unexpected punchline",
    "objection": "Skeptic test",
    "surprise": "Silent disbelief",
    "relatability": "Silent recognition",
}


def normalize(template):
    if re.search(r"[{}]", template):
        raise ValueError("Invalid template syntax")
    slots = []

    def slot(m):
        name = re.sub(r"[ -]+", "_", m[1].strip().lower())
        if not re.fullmatch("[a-z][a-z_]{0,49}", name):
            raise ValueError("Invalid slot")
        slots.append(name)
        return "{" + name + "}"

    result = re.sub(r"\[([^\[\]]+)\]", slot, template)
    if not result.strip() or re.search(r"[\[\]]", result):
        raise ValueError("Incomplete template")
    return result, slots


def number(value, kind=int):
    if value in ("", None):
        return None
    n = kind(value)
    if isinstance(value, bool) or not math.isfinite(n) or n < 0 or float(value) != n:
        raise ValueError("Invalid numeric metric")
    return n


def observation(row, source):
    platform = row["platform"]
    url = urlsplit(row["postUrl"])
    host = {"Instagram": "instagram.com", "TikTok": "tiktok.com"}[platform]
    if url.scheme != "https" or url.hostname not in (host, "www." + host) or url.username:
        raise ValueError("Unexpected post URL")
    post = url.path.rstrip("/").split("/")[-1]
    if not post or not row["referenceId"]:
        raise ValueError("Missing identifier")
    at = date.fromisoformat(row["metricsAsOf"])
    if date.fromisoformat(row["postedAt"]) > at:
        raise ValueError("Observation predates publication")
    metrics = {
        k: number(row.get(k))
        for k in ("views", "likes", "comments", "saves", "shares", "creatorFollowers")
    }
    for k in ("viewsPerFollower", "engagementRatePct", "saveRatePct"):
        metrics[k] = number(row.get(k), float)
    views = metrics["views"]
    if views and metrics["saves"] is not None:
        rate = 100 * metrics["saves"] / views
        if metrics["saveRatePct"] is not None and abs(rate - metrics["saveRatePct"]) > 0.0051:
            raise ValueError("Inconsistent save rate")
        metrics["saveRatePct"] = rate
    else:
        metrics["saveRatePct"] = None
    fields = (
        "referenceId sourceMethod url platform brand industry topic language "
        "creator postedAt hookType style dataset slug review"
    )
    data = {k: row.get(k) for k in fields.split()}
    data.update(
        source=source,
        post=post,
        postUrl=url._replace(query="", fragment="").geturl(),
        durationSec=number(row.get("durationSec"), float),
        status="research_only",
        permissions=[],
        availability="unverified",
    )
    return digest_json([source, platform, post]), at, data, metrics


def ingest(db, doc, source, apply=False):
    counts = Counter()
    if apply:
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:source,0))"),
            {"source": "hooks/" + source},
        )
    links = {}
    patterns = {}
    for i, p in enumerate(doc["patterns"], 1):
        try:
            template, slots = normalize(p["template"])
            name = p["pattern"].strip()
            if not name or not p["patternId"] or p["patternId"] in links:
                raise ValueError("Missing or repeated pattern ID")
            key = digest_json([source, name.casefold(), template.casefold()])
            links[p["patternId"]] = key
            angle = next(
                (k for k, names in ANGLES.items() if name in names.split("|")), "unclassified"
            )
            patterns[key] = dict(
                source=source,
                name=name,
                external=p["patternId"],
                template=template,
                required=slots,
                optional=[],
                triggers=[angle],
                industries=p.get("industries"),
                direction=p.get("openingDirection"),
                status="pending_review",
                version=1,
            )
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            counts["rejected"] += 1
            print("pattern", i, str(e))
    rows = {}
    for i, r in enumerate(doc["hooks"], 1):
        try:
            pattern = links[r["patternId"]]
            key, at, data, metrics = observation(r, source)
            if key in rows and at <= rows[key][0]:
                counts["duplicates"] += 1
                continue
            if key in rows:
                counts["superseded"] += 1
            rows[key] = at, data, metrics, pattern
            if any(not data[k] for k in ("brand", "industry", "creator", "language")):
                counts["incomplete"] += 1
                print("incomplete reference", i)
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError) as e:
            counts["rejected"] += 1
            print("reference", i, str(e))
    known = set(db.scalars(select(ResearchPattern.key).where(ResearchPattern.key.in_(patterns))))
    existing = {
        x.key: x for x in db.scalars(select(HookReference).where(HookReference.key.in_(rows)))
    }
    counts["patterns"] = len(patterns)
    counts["new_patterns"] = len(patterns) - len(known)
    if apply:
        db.add_all(ResearchPattern(key=k, data=v) for k, v in patterns.items() if k not in known)
        db.flush()
    snapshots = []
    for key, (at, data, metrics, pattern) in rows.items():
        old = existing.get(key)
        if old and old.latest >= at:
            counts["unchanged" if at == old.latest else "stale"] += 1
            continue
        counts["updated" if old else "new"] += 1
        if apply:
            ref = old or HookReference(key=key)
            ref.data, ref.latest, ref.pattern = data, at, pattern
            db.add(ref)
            snapshots.append(HookMetric(reference=key, observed=at, data=metrics))
    if apply:
        db.flush()
        db.add_all(snapshots)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--source", default="ugcformats")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    with get_factory(get_settings().database_url)() as db:
        counts = ingest(
            db, json.loads(args.file.read_text(encoding="utf-8-sig")), args.source, args.apply
        )
        print(dict(counts))
        if counts["rejected"]:
            raise SystemExit("Rejected rows. Nothing committed.")
        if args.apply:
            db.commit()


if __name__ == "__main__":
    main()
