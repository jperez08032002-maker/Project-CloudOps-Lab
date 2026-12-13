import unittest
from src.review import DeletionReviews

class DeletionReviewTests(unittest.TestCase):
    def test_single_use_and_scope(self):
        reviews = DeletionReviews()
        scope = ("corporate", "lab-admin", "bucket", "delete_object", "key")
        proof = reviews.issue(scope, ("Enabled", "version-1"))
        self.assertEqual(reviews.consume(proof, scope[:-1] + ("other",)), (False, None))
        self.assertEqual(reviews.consume(proof, scope), (True, ("Enabled", "version-1")))
        self.assertEqual(reviews.consume(proof, scope), (False, None))

    def test_expiry_and_capacity(self):
        t = [0]
        reviews = DeletionReviews(ttl=5, capacity=2, clock=lambda: t[0])
        first = reviews.issue("key")
        second = reviews.issue("key")
        third = reviews.issue("key")
        self.assertEqual(reviews.consume(first, "key"), (False, None))
        self.assertEqual(reviews.consume(second, "key"), (True, None))
        t[0] = 5
        self.assertEqual(reviews.consume(third, "key"), (False, None))
