#!/usr/bin/env python3
"""
Fetch HLTV scorebot packets with browser-like JA4/TLS impersonation.

This script uses curl_cffi (Chrome fingerprint) and Engine.IO polling
to subscribe to match updates from scorebot-lb.hltv.org.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from curl_cffi import requests
from curl_cffi.const import CurlHttpVersion


MATCH_URL_RE = re.compile(r"/matches/(?P<id>\d+)")


@dataclass
class MatchMeta:
    match_id: int
    scorebot_url: str
    page_url: str


def _extract_json_obj(text: str) -> Dict[str, Any]:
    match = re.search(r"\{.*\}", text)
    if not match:
        raise ValueError("Could not locate handshake JSON payload")
    return json.loads(match.group(0))


def _decode_engineio_payload(payload: str) -> List[str]:
    packets: List[str] = []
    i = 0
    n = len(payload)
    while i < n:
        while i < n and ord(payload[i]) < 32:
            i += 1
        if i >= n:
            break
        j = i
        while j < n and payload[j].isdigit():
            j += 1
        if j < n and payload[j] == ":" and j > i:
            length = int(payload[i:j])
            start = j + 1
            end = min(start + length, n)
            packets.append(payload[start:end])
            i = end
            continue
        k = i
        while k < n and ord(payload[k]) >= 32:
            k += 1
        packets.append(payload[i:k])
        i = k
    cleaned: List[str] = []
    for p in packets:
        p2 = re.sub(r"^[^\x20-\x7e]+", "", p)
        if p2:
            cleaned.append(p2)
    return cleaned


def _encode_engineio_packet(packet: str) -> str:
    return f"{len(packet)}:{packet}"


def _extract_match_meta(session: requests.Session, match_url: str) -> MatchMeta:
    resp = session.get(match_url)
    if resp.status_code != 200:
        raise RuntimeError(f"Failed to fetch match page: HTTP {resp.status_code}")
    html = resp.text

    id_match = MATCH_URL_RE.search(resp.url or match_url)
    if not id_match:
        id_match = MATCH_URL_RE.search(match_url)
    if not id_match:
        raise ValueError("Could not extract match id from URL")
    match_id = int(id_match.group("id"))

    scorebot_id_match = re.search(r'data-scorebot-id="(\d+)"', html)
    scorebot_url_match = re.search(r'data-scorebot-url="([^"]+)"', html)
    if not scorebot_id_match or not scorebot_url_match:
        raise ValueError("Could not extract scorebot metadata from match page")

    scorebot_id = int(scorebot_id_match.group(1))
    scorebot_url = scorebot_url_match.group(1).rstrip("/")
    if scorebot_id != match_id:
        match_id = scorebot_id

    return MatchMeta(match_id=match_id, scorebot_url=scorebot_url, page_url=resp.url)


def fetch_scorebot_packets(
    meta: MatchMeta,
    poll_count: int,
    poll_timeout_s: int,
    delay_s: float,
    extra_events: Optional[List[str]] = None,
) -> Dict[str, Any]:
    session = requests.Session(
        impersonate="chrome131",
        timeout=poll_timeout_s,
        http_version=CurlHttpVersion.V1_1,
    )

    headers = {
        "Origin": "https://www.hltv.org",
        "Referer": meta.page_url,
        "Accept-Language": "en-US,en;q=0.9",
        "Pragma": "no-cache",
        "Cache-Control": "no-cache",
    }

    handshake = session.get(
        f"{meta.scorebot_url}/socket.io/",
        params={"EIO": "3", "transport": "polling", "t": str(int(time.time() * 1000))},
        headers=headers,
    )
    if handshake.status_code != 200:
        raise RuntimeError(f"Handshake failed: HTTP {handshake.status_code}")
    hs_json = _extract_json_obj(handshake.text)
    sid = hs_json["sid"]

    poll_url = (
        f"{meta.scorebot_url}/socket.io/"
        f"?EIO=3&transport=polling&sid={sid}&t={int(time.time() * 1000)}"
    )

    ready_payload = json.dumps({"token": "", "listId": str(meta.match_id)}, separators=(",", ":"))
    sent_packets = ["40", f'42["readyForMatch",{json.dumps(ready_payload)}]']
    if extra_events:
        sent_packets.extend(extra_events)

    for packet in sent_packets:
        payload = _encode_engineio_packet(packet)
        post_resp = session.post(
            poll_url,
            data=payload,
            headers={"Content-Type": "text/plain;charset=UTF-8", **headers},
        )
        if post_resp.status_code != 200:
            raise RuntimeError(
                f"Send packet failed ({packet[:24]}...): HTTP {post_resp.status_code}"
            )

    received: List[Dict[str, Any]] = []
    for idx in range(poll_count):
        try:
            resp = session.get(poll_url, headers=headers)
            packets = _decode_engineio_payload(resp.text)
            received.append(
                {
                    "poll_index": idx,
                    "http_status": resp.status_code,
                    "raw": resp.text,
                    "packets": packets,
                }
            )
        except Exception as exc:  # pylint: disable=broad-except
            received.append(
                {
                    "poll_index": idx,
                    "error": str(exc),
                }
            )
        time.sleep(delay_s)

    return {
        "match_id": meta.match_id,
        "scorebot_url": meta.scorebot_url,
        "page_url": meta.page_url,
        "handshake": hs_json,
        "sent_packets": sent_packets,
        "received": received,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fetch HLTV scorebot packets via JA4-style impersonation")
    parser.add_argument(
        "--match-url",
        default="https://www.hltv.org/matches/2390825/eyeballers-vs-fokus-pgl-bucharest-2026-europe-closed-qualifier",
        help="HLTV match URL",
    )
    parser.add_argument(
        "--poll-count",
        type=int,
        default=8,
        help="How many polling requests to perform",
    )
    parser.add_argument(
        "--poll-timeout",
        type=int,
        default=20,
        help="Per-request timeout seconds",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay between polling requests (seconds)",
    )
    parser.add_argument(
        "--event",
        action="append",
        default=[],
        help='Extra Socket.IO event packet body, e.g. \'42["getFullLog",{"matchId":2390825}]\'',
    )
    parser.add_argument(
        "--output",
        default="scorebot_packets.json",
        help="Output JSON path",
    )
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()

    setup_session = requests.Session(impersonate="chrome131", timeout=args.poll_timeout)
    meta = _extract_match_meta(setup_session, args.match_url)

    result = fetch_scorebot_packets(
        meta=meta,
        poll_count=args.poll_count,
        poll_timeout_s=args.poll_timeout,
        delay_s=args.delay,
        extra_events=args.event,
    )

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"Wrote {args.output}")
    print(f"match_id={result['match_id']} scorebot_url={result['scorebot_url']}")
    print(f"sent_packets={len(result['sent_packets'])} polls={len(result['received'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
