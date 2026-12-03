#!/usr/bin/env python3
"""Fill a Typecast install with demo content through its REST API.

    TYPECAST_PASSWORD=... python3 scripts/dev/seed-demo.py https://typecast.example.com you@example.com
    python3 scripts/dev/seed-demo.py --local http://127.0.0.1:8100

scripts/dev/demo-archive.sh wraps the second form to produce a backup file of
the demo content, for importing on an install where you sign in with a provider.

Creates an original demo series: two works, three chapters each, a few scenes
of prose, and codex entries linked to the series. For pre-prod and screenshot
instances, so real manuscripts never need to leave production.

Signs in with a password (prompted for if TYPECAST_PASSWORD is unset), so the
account must be a password account. Safe to re-run: it stops if the demo series
already exists. It also refuses an account whose library already holds other
works unless --force is given, because the usual mistake is pointing it at the
wrong install.

Standard library only.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
import urllib.error
import urllib.request

log = logging.getLogger("seed-demo")

SERIES_TITLE = "The Saltmarsh Almanac"
AUTHOR = "M. R. Fenwick"

CODEX = [
    ("character", "Ada Wren", "Lighthouse keeper's daughter who keeps the almanac.",
     "Seventeen at the start of *The Tide Clock*. Writes everything down, including things she should not."),
    ("character", "Tobias Marsh", "Ferryman, older than he admits.",
     "Knows the channels by sound. Owes the Wren family a debt he never names."),
    ("character", "Inspector Hale", "Customs officer posted to Saltmarsh against her wishes.",
     "Precise, tired, and the first outsider to take the almanac seriously."),
    ("location", "Saltmarsh", "A fen village at the mouth of the Ouse, half of it below the spring tide line.",
     "Two streets, one chapel, the ferry stage, and the lighthouse on the shingle spit."),
    ("location", "The Spit Light", "The lighthouse at the end of the shingle spit.",
     "Its lamp has been dark since the storm of '31. Ada still winds the clock."),
    ("item", "The Almanac", "A ledger of tides, weather, and debts, kept by every Wren since 1790.",
     "Some entries predict tides that have not happened yet."),
]

WORKS = [
    {
        "title": "The Tide Clock",
        "description": "Book one. A clock that keeps tomorrow's tides, and the girl who winds it.",
        "chapters": [
            ("The Spring Tide", [
                ("Ada", ("The water came up the High Street at four in the morning, the way the almanac said it would, "
                        "and Ada stood on the chapel step and counted the doors it reached.\n\n"
                        "Eleven. The book had said eleven. She wrote the number in the margin anyway, because her "
                        "grandmother had taught her that a prediction was only half a fact until somebody checked it.")),
                ("Ada", ("Tobias was already at the ferry stage when she got there, bailing with a saucepan.\n\n"
                        "\"You knew,\" he said, not looking up.\n\n"
                        "\"Everyone knew. It's a spring tide.\"\n\n"
                        "\"Not this high.\" He tipped the saucepan over the side. \"Nobody knew this high but you.\"")),
            ]),
            ("The Customs House", [
                ("Hale", ("Inspector Hale had been told Saltmarsh had no crime, which in her experience meant it had "
                         "no one who reported it.\n\n"
                         "The customs house smelled of wet rope. Her predecessor had left a kettle, a calendar from "
                         "1929, and a ledger with every page after March torn out.")),
            ]),
            ("Winding", [
                ("Ada", ("The clock in the Spit Light had two faces. One told the time. The other told the water, "
                        "and it ran a day ahead.\n\n"
                        "Ada wound them both every evening, forty turns each, and every evening the second face "
                        "showed her the same thing: a tide higher than the chapel step, three weeks from now.")),
                ("Ada", ("She did not write that one down.\n\n"
                        "***\n\n"
                        "In the morning there was a stranger on the ferry, a woman in a grey coat holding her hat "
                        "on against the wind, and Tobias was rowing slower than Ada had ever seen him row.")),
            ]),
        ],
    },
    {
        "title": "The Drowned Ledger",
        "description": "Book two. The missing pages turn up, and they are in Ada's handwriting.",
        "chapters": [
            ("Low Water", [
                ("Hale", ("At low water the old sea wall showed itself like a jaw. Hale walked it with the torn "
                         "ledger under her arm and found the first missing page wedged between two stones, dry.")),
            ]),
            ("A Debt Remembered", [
                ("Tobias", ("Tobias had promised Ada's grandmother two things. The first was to row anyone who "
                           "asked. The second he had kept for forty years by never thinking about it, and now the "
                           "inspector was asking him to.")),
                ("Tobias", ("\"It's her writing,\" Hale said, laying the page on his table. \"Ada's. Dated 1931.\"\n\n"
                           "\"She wasn't born.\"\n\n"
                           "\"No,\" said Hale. \"So you see my difficulty.\"")),
            ]),
            ("The Lamp", [
                ("Ada", ("The lamp had not been lit since the storm. Ada found the oil where her grandmother had "
                        "hidden it, behind the tide tables, and the matches in the almanac itself, pressed flat "
                        "between two pages like flowers.")),
            ]),
        ],
    },
]


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.token: str | None = None

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            raise SystemExit(f"{method} {path} failed: HTTP {exc.code} {detail}") from None
        log.debug("%s %s ok", method, path)
        return json.loads(raw) if raw else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("url", help="Base URL of the install, e.g. https://preprod.example.com")
    parser.add_argument("email", nargs="?", help="A password account on that install")
    parser.add_argument("--local", action="store_true",
                        help="The install runs in local mode, which signs every request in as its "
                             "local user; skip signing in")
    parser.add_argument("--force", action="store_true",
                        help="Seed even though the account already has other works")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(message)s")

    api = Api(args.url)
    if args.local:
        log.info("Using %s in local mode", api.base)
    else:
        if not args.email:
            parser.error("email is required unless --local is given")
        password = os.environ.get("TYPECAST_PASSWORD") or getpass.getpass(f"Password for {args.email}: ")
        api.token = api.call("POST", "/api/auth/login", {"email": args.email, "password": password})["token"]
        log.info("Signed in to %s as %s", api.base, args.email)

    series = api.call("GET", "/api/series/")
    if any(s["title"] == SERIES_TITLE for s in series):
        log.info("'%s' already exists; nothing to do", SERIES_TITLE)
        return 0
    works = api.call("GET", "/api/works/")
    if works and not args.force:
        log.error("This account already has %d work(s). Refusing to add demo content to what may be "
                  "a real library; re-run with --force if this is intended.", len(works))
        return 1

    s = api.call("POST", "/api/series/", {
        "title": SERIES_TITLE,
        "description": "A fen village, a lighthouse that went dark, and an almanac that is never wrong.",
        "ai_instructions": "Third person, past tense, close on one character per scene. Spare prose; "
                           "dialogue carries the weather.",
    })
    log.info("Series: %s", s["title"])

    work_ids = []
    for order, w in enumerate(WORKS):
        work = api.call("POST", "/api/works/", {
            "series_id": s["id"], "title": w["title"], "author": AUTHOR,
            "description": w["description"], "sort_order": order, "genre": ["Mystery"],
        })
        work_ids.append(work["id"])
        scenes = 0
        for number, (title, chapter_scenes) in enumerate(w["chapters"], start=1):
            chapter = api.call("POST", f"/api/{work['id']}/chapters",
                               {"title": title, "number": number, "sort_order": number})
            for i, (pov, text) in enumerate(chapter_scenes):
                api.call("POST", f"/api/chapters/{chapter['id']}/scenes", {
                    "sort_order": i, "status": "draft", "pov_character": pov, "content": text,
                })
                scenes += 1
        log.info("Work: %s (%d chapters, %d scenes)", work["title"], len(w["chapters"]), scenes)

    for entry_type, name, description, content in CODEX:
        api.call("POST", "/api/codex/", {
            "entry_type": entry_type, "name": name, "description": description, "content": content,
            "series_ids": [s["id"]],
        })
    log.info("Codex: %d entries", len(CODEX))
    log.info("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
