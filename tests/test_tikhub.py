from __future__ import annotations

import unittest

from hotspot_radar.tikhub import parse_posts, parse_trends


class TikHubParserTests(unittest.TestCase):
    def test_parses_normalized_tweet_shape(self):
        payload = {
            "code": 200,
            "data": {
                "tweet_id": "1234567890123456789",
                "text": "Cat videos #Cats",
                "created_at": "2026-07-13T12:00:00Z",
                "favorite_count": 4210,
                "retweet_count": 880,
                "reply_count": 192,
                "quote_count": 64,
                "views": 312000,
                "author": {"screen_name": "YouTube"},
                "entities": {"hashtags": [{"text": "Cats"}]},
            },
        }
        posts = parse_posts(payload, fetched_at=2_000_000_000)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].author, "youtube")
        self.assertEqual(posts[0].hashtags, ("cats",))
        self.assertEqual(posts[0].reposts, 880)
        self.assertEqual(posts[0].views, 312000)

    def test_parses_twitter_graphql_result_shape(self):
        payload = {
            "data": {
                "result": {
                    "rest_id": "1234567890123456789",
                    "core": {
                        "user_results": {
                            "result": {
                                "legacy": {"screen_name": "vladtenev"}
                            }
                        }
                    },
                    "legacy": {
                        "full_text": "A head start matters",
                        "created_at": "Mon Jul 13 12:00:00 +0000 2026",
                        "favorite_count": 50,
                        "retweet_count": 8,
                        "reply_count": 2,
                        "quote_count": 1,
                    },
                    "views": {"count": "1200"},
                }
            }
        }
        posts = parse_posts(payload, fetched_at=2_000_000_000)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].author, "vladtenev")
        self.assertEqual(posts[0].text, "A head start matters")
        self.assertEqual(posts[0].views, 1200)

    def test_parses_and_deduplicates_trends(self):
        payload = {
            "data": [
                {"name": "Cat Videos", "tweet_volume": 100000, "url": "/search"},
                {"name": "cat videos", "tweet_volume": 120000, "url": "/search"},
            ]
        }
        trends = parse_trends(payload, "United States")
        self.assertEqual(len(trends), 1)
        self.assertEqual(trends[0].volume, 120000)


if __name__ == "__main__":
    unittest.main()
