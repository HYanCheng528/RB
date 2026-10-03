from __future__ import annotations

import argparse
import json

from hotspot_radar.media_reference import resolve_media_reference
from hotspot_radar.storage import HotspotStore


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Resolve and normalize media references on existing Pons candidates."
    )
    parser.add_argument("--database", required=True)
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--timeout", type=float, default=2.0)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    store = HotspotStore(args.database)
    counts = {"examined": 0, "resolved": 0, "direct": 0, "unavailable": 0}
    for candidate in store.candidates(limit=max(1, args.limit), since=0):
        if str(candidate.get("category", "")) != "pons_copy":
            continue
        source_url = str(
            candidate.get("source_media_url")
            or candidate.get("selected_image_url")
            or ""
        ).strip()
        if not source_url:
            continue
        counts["examined"] += 1
        result = resolve_media_reference(source_url, timeout=args.timeout)
        counts[result.status] = counts.get(result.status, 0) + 1
        if not args.dry_run:
            store.update_candidate_media(
                str(candidate["candidate_id"]),
                source_media_url=result.source_url,
                image_url=result.image_url,
                media_status=result.status,
                media_error=result.error,
            )
    print(json.dumps(counts, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
