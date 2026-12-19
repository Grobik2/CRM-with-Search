import json
import unittest
from unittest.mock import patch
import httpx
from pydantic import ValidationError
from offer_review import ReviewRequest, review


class OfferReviewTests(unittest.TestCase):
    def setUp(self):
        self.data = ReviewRequest(query="ST4000VX016", titles=["Seagate 4 TB https://example.org"])
        self.args = (self.data, "test", "https://example.org", "mock")

    @patch("offer_review.httpx.post")
    def test_no_key(self, post):
        self.assertFalse(review(self.data, "", "", "")["available"])
        post.assert_not_called()

    @patch("offer_review.httpx.post")
    def test_classification(self, post):
        post.return_value.json.return_value = {"choices":[{"message":{"content":'{"labels":["uncertain"]}'}}]}
        self.assertEqual(review(*self.args)["labels"], ["uncertain"])
        prompt = json.loads(post.call_args.kwargs["json"]["messages"][1]["content"])
        self.assertNotIn("https:", prompt["titles"][0])

    @patch("offer_review.httpx.post")
    def test_fallback(self, post):
        for v in ["not json", '{"labels":["<script>"]}', '{"labels":[]}', '{}']:
            post.return_value.json.return_value = {"choices":[{"message":{"content":v}}]}
            self.assertFalse(review(*self.args)["available"])
        post.side_effect = httpx.TimeoutException("timeout")
        self.assertFalse(review(*self.args)["available"])

    def test_limits(self):
        with self.assertRaises(ValidationError):
            ReviewRequest(query="disk", titles=["disk"] * 11)
        with self.assertRaises(ValidationError):
            ReviewRequest(query="disk", titles=["disk"], price=500)
