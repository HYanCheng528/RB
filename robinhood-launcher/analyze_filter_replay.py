from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter
from dataclasses import fields
from pathlib import Path
from typing import Any

from hotspot_radar.config import load_hotspot_settings
from hotspot_radar.material import MaterialProcessor
from hotspot_radar.models import MediaAsset, SocialPost


POST_FIELDS = {field.name for field in fields(SocialPost)}
TUPLE_FIELDS = {
    "media_urls",
    "hashtags",
    "referenced_media_urls",
    "mentions",
    "expanded_urls",
    "matched_rule_tags",
}


class OfflineCatDetector:
    """Keep historical rule replays deterministic without redownloading old X media."""

    last_error = "offline_visual_replay"

    def detects_cat(self, preview_url: str) -> bool:
        return False


def _post(value: dict[str, Any]) -> SocialPost:
    payload = {key: item for key, item in value.items() if key in POST_FIELDS}
    for key in TUPLE_FIELDS:
        payload[key] = tuple(payload.get(key) or ())
    for key in ("media_assets", "referenced_media_assets"):
        payload[key] = tuple(
            MediaAsset.from_mapping(item) for item in payload.get(key) or ()
        )
    return SocialPost(**payload)


def _candidate_payloads(database: Path) -> dict[str, dict[str, Any]]:
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    result: dict[str, dict[str, Any]] = {}
    for row in connection.execute("SELECT candidate_id, payload_json FROM candidates"):
        try:
            result[str(row["candidate_id"])] = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            result[str(row["candidate_id"])] = {}
    connection.close()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Replay historically traded launch sources through the current material filter"
    )
    parser.add_argument("--database", required=True)
    parser.add_argument("--outcomes", required=True)
    parser.add_argument("--config", default="hotspot_config.json")
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--offline-visual",
        action="store_true",
        help="Skip downloads and report a conservative text/metadata-only replay",
    )
    parser.add_argument(
        "--show-filtered",
        action="store_true",
        help="Print a compact audit line for each historically traded filtered source",
    )
    args = parser.parse_args()

    outcomes = json.loads(Path(args.outcomes).read_text(encoding="utf-8"))
    outcome_rows = list(outcomes.get("rows", []))
    traded_rows = [row for row in outcome_rows if row.get("externally_traded")]
    by_candidate: dict[str, list[dict[str, Any]]] = {}
    for row in outcome_rows:
        by_candidate.setdefault(str(row["candidate_id"]), []).append(row)

    payloads = _candidate_payloads(Path(args.database))
    settings = load_hotspot_settings(args.config)
    processor = MaterialProcessor(
        cat_detector=OfflineCatDetector() if args.offline_visual else None,
        editorial_accounts=settings.editorial_accounts,
    )
    replayed: list[dict[str, Any]] = []
    for candidate_id, token_rows in by_candidate.items():
        candidate = payloads.get(candidate_id, {})
        source_posts = candidate.get("source_posts") or []
        if not source_posts:
            replayed.append(
                {
                    "candidate_id": candidate_id,
                    "action": "unknown",
                    "skip_reason": "source_post_missing",
                    "tokens_count": len(token_rows),
                    "traded_tokens": sum(bool(row.get("externally_traded")) for row in token_rows),
                    "external_fee_wei": sum(int(row.get("external_fee_wei", 0)) for row in token_rows),
                }
            )
            continue
        source = source_posts[0]
        decision = processor.process(_post(source))
        replayed.append(
            {
                "candidate_id": candidate_id,
                "action": decision.action,
                "skip_reason": decision.skip_reason,
                "replayed_name": decision.name,
                "original_name": str(candidate.get("suggested_name", "")),
                "category": str(candidate.get("category", "general")),
                "author": str(source.get("author", "")),
                "source_channel": str(source.get("source_channel", "")),
                "event_type": str(source.get("event_type", "post")),
                "post_id": str(source.get("post_id", "")),
                "url": str(source.get("referenced_url") or source.get("url") or ""),
                "text": str(source.get("text", "")),
                "referenced_text": str(source.get("referenced_text", "")),
                "has_media": bool(
                    source.get("media_urls") or source.get("referenced_media_urls")
                ),
                "tokens_count": len(token_rows),
                "traded_tokens": sum(
                    bool(row.get("externally_traded")) for row in token_rows
                ),
                "external_fee_wei": sum(int(row.get("external_fee_wei", 0)) for row in token_rows),
                "tokens": [
                    {
                        "job_id": int(row["job_id"]),
                        "name": str(row.get("name", "")),
                        "variant_index": int(row.get("variant_index", 0)),
                        "external_fee_wei": int(row.get("external_fee_wei", 0)),
                    }
                    for row in token_rows
                ],
            }
        )

    traded_sources = [row for row in replayed if row["traded_tokens"]]
    actions = Counter(row["action"] for row in traded_sources)
    reasons = Counter(
        row["skip_reason"] for row in traded_sources if row["action"] != "launch"
    )
    filtered = [row for row in traded_sources if row["action"] != "launch"]
    group_rows: dict[str, list[dict[str, Any]]] = {}
    for row in replayed:
        key = "accepted" if row["action"] == "launch" else row["skip_reason"]
        group_rows.setdefault(key, []).append(row)
    decision_groups = {}
    for key, members in sorted(group_rows.items()):
        traded_members = [row for row in members if row["traded_tokens"]]
        decision_groups[key] = {
            "source_posts": len(members),
            "traded_source_posts": len(traded_members),
            "source_post_trade_rate": len(traded_members) / len(members),
            "tokens": sum(row["tokens_count"] for row in members),
            "traded_tokens": sum(row["traded_tokens"] for row in members),
            "external_fee_wei": sum(row["external_fee_wei"] for row in members),
        }
    output = {
        "summary": {
            "traded_tokens": len(traded_rows),
            "source_posts": len(replayed),
            "traded_source_posts": len(traded_sources),
            "accepted_source_posts": actions["launch"],
            "filtered_source_posts": len(filtered),
            "accepted_traded_tokens": sum(
                row["traded_tokens"] for row in replayed if row["action"] == "launch"
            ),
            "filtered_traded_tokens": sum(row["traded_tokens"] for row in filtered),
            "filtered_external_fee_wei": sum(row["external_fee_wei"] for row in filtered),
            "filter_reasons": dict(reasons.most_common()),
            "visual_classifier_error": processor.cat_detector.last_error,
        },
        "decision_groups": decision_groups,
        "rows": sorted(
            replayed,
            key=lambda row: (
                row["action"] == "launch",
                -int(row.get("external_fee_wei", 0)),
            ),
        ),
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(output["summary"], ensure_ascii=False, indent=2))
    if args.show_filtered:
        for row in filtered:
            text = " ".join(str(row.get("text", "")).split())[:160]
            print(
                f"{row['skip_reason']} | {row['source_channel']} | "
                f"{row['author']} | {row['event_type']} | "
                f"traded={row['traded_tokens']} | {text}"
            )


if __name__ == "__main__":
    main()
