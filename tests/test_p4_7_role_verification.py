"""Public-context tests for comment attribution across role bindings."""
from __future__ import annotations

import unittest
from unittest import mock

from super_agent.engine_parts import role_sessions as roles

THREAD = "owner/demo#7"


class Attributed(unittest.TestCase):
    def test_exact_claim_is_required(self):
        self.assertTrue(roles.attributed({"qa-one"}, {"session_key": "qa-one"}))
        self.assertFalse(roles.attributed({"qa-one"}, {"session_key": "qa-two"}))
        self.assertFalse(roles.attributed({"qa-one"}, {}))
        self.assertFalse(roles.attributed(set(), {"session_key": "qa-one"}))

    def test_worker_uses_only_the_bound_name(self):
        comment = {"session_key": "wk-demo-12345678"}
        self.assertTrue(roles.worker_attributed(
            {"name": "wk-demo-12345678"}, comment))
        self.assertFalse(roles.worker_attributed(
            {"name": "wk-other"}, comment))
        self.assertFalse(roles.worker_attributed({}, comment))
        self.assertFalse(roles.worker_attributed(None, comment))


class VerifiedRole(unittest.TestCase):
    def context(self, **changes):
        values = {"pm": lambda thread, comment: False,
                  "review": lambda thread, comment: False,
                  "at": lambda thread, comment: False,
                  "delivery": lambda thread, comment: False}
        values.update(changes)
        return roles.VerificationContext(**values)

    def test_first_matching_binding_maps_the_claimed_key(self):
        called = []
        ctx = self.context(review=lambda thread, comment: called.append("review") or True,
                           at=lambda thread, comment: called.append("at") or True)
        with mock.patch.object(roles.envelope, "from_role_of",
                               return_value="qa") as convert:
            result = roles.verified_role(ctx, THREAD, {"session_key": "qa-one"})
        self.assertEqual(result, "qa")
        self.assertEqual(called, ["review", "at"])
        convert.assert_called_once_with("qa-one", "", verified=True)

    def test_no_matching_binding_is_unverified_without_mapping(self):
        with mock.patch.object(roles.envelope, "from_role_of") as convert:
            self.assertEqual(roles.verified_role(
                self.context(), THREAD, {"session_key": "unknown"}), "")
        convert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
