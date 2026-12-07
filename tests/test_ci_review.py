import unittest
from unittest.mock import patch

from ci_review import check


class HumanReviewTests(unittest.TestCase):
    context = "agent-eval/review/7/901/1"

    def review(self, login="maintainer", sha="head", state="APPROVED", verb="approve"):
        return dict(user=dict(login=login, type="User"), commit_id=sha, state=state,
                    body=f"Trax {verb} {self.context}")

    def check_review(self, reviews, permission="write", state="pending", hard=False):
        statuses = [dict(context=self.context, state=state, target_url="https://example.invalid/run")]
        if hard:
            statuses.append(dict(context="agent-eval/observed-policy-failure", state="failure"))
        posted = []
        def api(endpoint, *args, pages=False):
            if pages:
                return reviews if endpoint.endswith("/reviews") else statuses
            if args:
                posted.append(args)
                return {}
            return dict(permission=permission)
        with patch("ci_review.api", side_effect=api):
            code = check("owner/repo", "head", "7", "author")
        return code, posted

    def test_only_an_independent_write_reviewer_on_this_commit_can_approve(self):
        for reviews, access in [([], "write"), ([self.review(login="author")], "admin"),
                                ([self.review(sha="old")], "write"), ([self.review()], "read"),
                                ([self.review(state="DISMISSED")], "write")]:
            self.assertEqual(self.check_review(reviews, access), (1, []))
        code, posted = self.check_review([self.review()])
        self.assertEqual(code, 0)
        self.assertIn("state=success", posted[0])
        self.assertEqual(self.check_review([self.review()], hard=True), (1, []))

    def test_rejection_latches_and_removed_approval_reholds(self):
        rejected = self.review(state="CHANGES_REQUESTED", verb="reject")
        code, posted = self.check_review([self.review(), rejected])
        self.assertEqual(code, 1)
        self.assertIn("context=agent-eval/observed-policy-failure", posted[0])
        code, posted = self.check_review([], state="success")
        self.assertEqual(code, 1)
        self.assertIn("state=pending", posted[0])
