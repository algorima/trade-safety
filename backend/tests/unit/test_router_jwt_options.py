"""create_trade_safety_router forwards the JWT audience and token-kind options."""

import unittest
from unittest.mock import MagicMock, patch

from trade_safety.api import router as router_module


def _build(**options):
    with patch.object(router_module, "TradeSafetyRouter") as router_cls:
        router_module.create_trade_safety_router(
            openai_api=MagicMock(),
            model_settings=MagicMock(),
            jwt_settings=MagicMock(secret_key="secret"),
            db_session_factory=MagicMock(),
            manager_factory=MagicMock(),
            user_info_provider=None,
            **options,
        )
    return router_cls.call_args.kwargs


class RouterJwtOptionsTest(unittest.TestCase):
    def test_options_are_omitted_when_unset(self):
        # aioia-core < 4.1 rejects unknown keyword arguments.
        kwargs = _build()
        self.assertNotIn("jwt_audience", kwargs)
        self.assertNotIn("jwt_accepted_token_type", kwargs)

    def test_options_are_forwarded(self):
        kwargs = _build(
            jwt_audience="https://api.example.com",
            jwt_accepted_token_type="access",
        )
        self.assertEqual(kwargs["jwt_audience"], "https://api.example.com")
        self.assertEqual(kwargs["jwt_accepted_token_type"], "access")


if __name__ == "__main__":
    unittest.main()
