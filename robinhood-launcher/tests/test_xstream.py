from __future__ import annotations

import json
import threading
import unittest
from unittest.mock import patch

from hotspot_radar.xstream import XFilteredStream, parse_stream_post


class XStreamTests(unittest.TestCase):
    def test_post_handler_error_does_not_stop_the_stream(self):
        stop = threading.Event()
        payloads = [
            {
                "data": {
                    "id": str(index),
                    "author_id": "7",
                    "text": f"Meme {index}",
                },
                "includes": {
                    "users": [{"id": "7", "username": "Creator"}]
                },
            }
            for index in (1, 2)
        ]

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def __iter__(self):
                return iter(
                    json.dumps(payload).encode("utf-8") for payload in payloads
                )

        seen: list[str] = []

        def handle(post):
            seen.append(post.post_id)
            if post.post_id == "1":
                raise RuntimeError("bad post")
            stop.set()

        stream = XFilteredStream("token", "https://api.x.com", ["meme"])
        stream._rules_ready = True
        with patch("hotspot_radar.xstream.urlopen", return_value=Response()):
            stream.run(handle, stop)

        self.assertEqual(seen, ["1", "2"])
        self.assertEqual(stream.handler_errors, 1)
        self.assertEqual(stream.last_handler_error, "bad post")

    def test_active_close_exits_stream_without_thread_exception(self):
        stop = threading.Event()

        class ClosingResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def __iter__(self):
                return self

            def __next__(self):
                stop.set()
                raise AttributeError("closed response has no fp")

        stream = XFilteredStream("token", "https://api.x.com", ["cats"])
        stream._rules_ready = True
        with patch("hotspot_radar.xstream.urlopen", return_value=ClosingResponse()):
            stream.run(lambda _post: None, stop)
        self.assertEqual(stream.last_error, "")
        self.assertEqual(stream.reconnects, 0)

    def test_parses_official_stream_payload(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "123",
                    "author_id": "7",
                    "text": "Cat videos #Cats",
                    "created_at": "2026-07-14T12:00:00Z",
                    "entities": {"hashtags": [{"tag": "Cats"}]},
                    "attachments": {"media_keys": ["m1"]},
                    "public_metrics": {"like_count": 4, "retweet_count": 2},
                },
                "includes": {
                    "users": [{"id": "7", "username": "YouTube"}],
                    "media": [{"media_key": "m1", "url": "https://img.test/cat.jpg"}],
                },
            },
            2_000_000_000,
        )
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post.author, "youtube")
        self.assertEqual(post.hashtags, ("cats",))
        self.assertEqual(post.media_urls, ("https://img.test/cat.jpg",))
        self.assertEqual(post.reposts, 2)

    def test_non_post_keepalive_payload_is_ignored(self):
        self.assertIsNone(parse_stream_post({"errors": []}, 1_000))

    def test_parses_reposter_and_original_author(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "124",
                    "author_id": "7",
                    "text": "Shared post",
                    "referenced_tweets": [{"type": "retweeted", "id": "123"}],
                },
                "includes": {
                    "users": [
                        {"id": "7", "username": "YouTube"},
                        {"id": "8", "username": "Creator"},
                    ],
                    "tweets": [
                        {"id": "123", "author_id": "8", "text": "Tiny penguin"}
                    ],
                },
            },
            2_000_000_000,
        )
        self.assertIsNotNone(post)
        assert post is not None
        self.assertTrue(post.is_repost)
        self.assertEqual(post.author, "youtube")
        self.assertEqual(post.text, "RT @Creator: Tiny penguin")
        self.assertEqual(post.public_dict()["reposted_author"], "creator")

    def test_stream_requires_a_token_and_rules(self):
        self.assertFalse(XFilteredStream("", "https://api.x.com", ["cats"]).configured)
        self.assertFalse(XFilteredStream("token", "https://api.x.com", []).configured)
        self.assertTrue(XFilteredStream("token", "https://api.x.com", ["cats"]).configured)

    def test_lookup_post_returns_fresh_like_and_spread_metrics(self):
        stream = XFilteredStream("token", "https://api.x.com", ["meme"])
        stream.http.json = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
            "data": {
                "id": "123",
                "author_id": "7",
                "text": "A meme called Relay",
                "created_at": "2026-07-14T12:00:00Z",
                "public_metrics": {
                    "like_count": 12,
                    "retweet_count": 3,
                    "quote_count": 2,
                },
            },
            "includes": {"users": [{"id": "7", "username": "Creator"}]},
        }
        post = stream.lookup_post("123", fetched_at=2_000_000_000)
        self.assertEqual(post.likes, 12)
        self.assertEqual(post.reposts + post.quotes, 5)

    def test_preserves_quote_chain_and_long_post_fields(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "200",
                    "author_id": "7",
                    "text": "short",
                    "note_tweet": {
                        "text": "@bankrbot launch QUOTED on robinhood chain",
                        "entities": {
                            "mentions": [{"username": "bankrbot"}],
                            "urls": [
                                {
                                    "url": "https://t.co/a",
                                    "expanded_url": "https://example.test/meme",
                                }
                            ],
                        },
                    },
                    "conversation_id": "199",
                    "referenced_tweets": [{"type": "quoted", "id": "150"}],
                },
                "includes": {
                    "users": [
                        {"id": "7", "username": "Scout"},
                        {"id": "8", "username": "Original"},
                    ],
                    "tweets": [
                        {
                            "id": "150",
                            "author_id": "8",
                            "text": "Original viral mascot",
                            "created_at": "2026-07-14T11:59:55Z",
                            "public_metrics": {
                                "like_count": 9,
                                "retweet_count": 2,
                                "quote_count": 1,
                            },
                            "attachments": {"media_keys": ["m2"]},
                        }
                    ],
                    "media": [
                        {"media_key": "m2", "url": "https://img.test/original.jpg"}
                    ],
                },
                "matching_rules": [
                    {"id": "1", "tag": "noxa-radar:bankr_command:0"}
                ],
            },
            2_000_000_000,
        )
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post.event_type, "quote")
        self.assertEqual(post.source_channel, "bankr_command")
        self.assertEqual(post.conversation_id, "199")
        self.assertEqual(post.referenced_author, "original")
        self.assertEqual(post.referenced_text, "Original viral mascot")
        self.assertEqual(
            post.referenced_media_urls, ("https://img.test/original.jpg",)
        )
        self.assertEqual(post.referenced_likes, 9)
        self.assertEqual(post.referenced_reposts + post.referenced_quotes, 3)
        self.assertGreater(post.referenced_created_at, 0)
        self.assertEqual(post.mentions, ("bankrbot",))
        self.assertEqual(post.expanded_urls, ("https://example.test/meme",))

    def test_bankr_rule_accepts_referenced_post_matches(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "201",
                    "author_id": "7",
                    "text": "@Bradenization @bankrbot Just that.",
                    "referenced_tweets": [{"type": "replied_to", "id": "151"}],
                },
                "includes": {
                    "users": [
                        {"id": "7", "username": "SlumPark"},
                        {"id": "8", "username": "Bradenization"},
                    ],
                    "tweets": [
                        {
                            "id": "151",
                            "author_id": "8",
                            "text": "Bankr can launch memecoins and build an app.",
                        }
                    ],
                },
                "matching_rules": [
                    {"id": "1", "tag": "noxa-radar:bankr_command:0"}
                ],
            },
            2_000_000_000,
        )
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post.source_channel, "bankr_command")

    def test_requested_expansions_include_referenced_media(self):
        params = XFilteredStream._tweet_params()
        self.assertIn(
            "referenced_tweets.id.attachments.media_keys", params["expansions"]
        )
        self.assertIn("variants", params["media.fields"])

    def test_video_and_animated_gif_keep_preview_alt_text_and_playback(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "gif-1",
                    "author_id": "7",
                    "text": "teacher dancing reaction video meme",
                    "attachments": {"media_keys": ["m1"]},
                },
                "includes": {
                    "users": [{"id": "7", "username": "Creator"}],
                    "media": [
                        {
                            "media_key": "m1",
                            "type": "animated_gif",
                            "preview_image_url": "https://pbs.twimg.com/media/gif.jpg",
                            "alt_text": "an orange cat dancing",
                            "width": 640,
                            "height": 640,
                            "variants": [
                                {
                                    "content_type": "video/mp4",
                                    "bit_rate": 256000,
                                    "url": "https://video.twimg.com/low.mp4",
                                },
                                {
                                    "content_type": "video/mp4",
                                    "bit_rate": 832000,
                                    "url": "https://video.twimg.com/high.mp4",
                                },
                            ],
                        }
                    ],
                },
            },
            2_000_000_000,
        )
        assert post is not None
        self.assertEqual(post.media_urls, ("https://pbs.twimg.com/media/gif.jpg",))
        self.assertEqual(post.media_assets[0].media_type, "animated_gif")
        self.assertEqual(post.media_assets[0].alt_text, "an orange cat dancing")
        self.assertEqual(
            post.media_assets[0].playback_url,
            "https://video.twimg.com/high.mp4",
        )

    def test_referenced_mentions_are_kept_for_involvement_policy(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "quote-mentions",
                    "author_id": "7",
                    "text": "This is the meme",
                    "referenced_tweets": [{"type": "quoted", "id": "root"}],
                },
                "includes": {
                    "users": [
                        {"id": "7", "username": "Scout"},
                        {"id": "8", "username": "Original"},
                    ],
                    "tweets": [
                        {
                            "id": "root",
                            "author_id": "8",
                            "text": "A mascot for @RobinhoodApp",
                            "entities": {
                                "mentions": [{"username": "RobinhoodApp"}]
                            },
                        }
                    ],
                },
            },
            2_000_000_000,
        )
        assert post is not None
        self.assertEqual(post.mentions, ("robinhoodapp",))

    def test_bankr_send_transfer_is_a_bankr_signal(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "202",
                    "author_id": "7",
                    "text": "@bankrbot send him 20m tokens of $BURGERS",
                    "entities": {"mentions": [{"username": "bankrbot"}]},
                },
                "includes": {
                    "users": [{"id": "7", "username": "Sender"}],
                },
                "matching_rules": [
                    {"id": "1", "tag": "noxa-radar:bankr_command:0"}
                ],
            },
            2_000_000_000,
        )
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post.source_channel, "bankr_command")

    def test_bankr_authored_reply_rule_wins_over_mention_rule(self):
        post = parse_stream_post(
            {
                "data": {
                    "id": "203",
                    "author_id": "8",
                    "text": (
                        "@sender Token: Reply Coin CA: "
                        "0x1111111111111111111111111111111111111111"
                    ),
                    "referenced_tweets": [{"type": "replied_to", "id": "202"}],
                    "entities": {"mentions": [{"username": "sender"}]},
                },
                "includes": {
                    "users": [{"id": "8", "username": "bankrbot"}],
                },
                "matching_rules": [
                    {"id": "1", "tag": "noxa-radar:bankr_command:0"},
                    {"id": "2", "tag": "noxa-radar:bankr_reply:0"},
                ],
            },
            2_000_000_000,
            {"bankrbot": "bankr_reply"},
        )
        self.assertIsNotNone(post)
        assert post is not None
        self.assertEqual(post.source_channel, "bankr_reply")
        self.assertEqual(post.event_type, "reply")


if __name__ == "__main__":
    unittest.main()
