"""Subjects and texts of the account mails."""

from __future__ import annotations

VERIFY_SUBJECT = "Verify your WikiWooWoo email address"
VERIFY_NEW_ACCOUNT = (
    "Welcome to WikiWooWoo.\n\n"
    "Please verify your email address by opening this link (valid for 24 hours):\n"
    "{link}\n\n"
    "If you did not request this account, you can ignore this email."
)
VERIFY_AGAIN = (
    "Please verify your email address by opening this link (valid for 24 hours):\n"
    "{link}\n"
)

ACCOUNT_EXISTS_SUBJECT = "You already have a WikiWooWoo account"
ACCOUNT_EXISTS = (
    "Someone tried to register a WikiWooWoo account with this email address, "
    "but an account already exists.\n\n"
    "Sign in at: {login_url}\n"
    "If you forgot your password, you can request a password reset."
)

RESET_SUBJECT = "Reset your WikiWooWoo password"
RESET = (
    "A password reset was requested for your WikiWooWoo account.\n\n"
    "Open this link to choose a new password (valid for 1 hour):\n"
    "{link}\n\n"
    "If you did not request this, you can safely ignore this email."
)

TOKENS_STILL_ACTIVE_SUBJECT = "Your WikiWooWoo password was changed"
TOKENS_STILL_ACTIVE = (
    "Your password has been updated and all browser sessions were signed out.\n\n"
    "The following personal API tokens remain active. Revoke any you no longer "
    "recognize in Settings:\n"
    "{tokens}\n"
)
