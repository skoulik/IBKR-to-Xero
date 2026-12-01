"""What both front ends over the store say about the same thing, worded once, so the CLI
and the window never put it differently (plan 2026-12-01, the window's modules).

Implements: AD-150
"""

from __future__ import annotations

# D9: beside the box that remembers the password on this computer.
REMEMBER_WARNING = (
    "The password is still needed on another computer, or after a Windows password reset "
    "(on a Mac, a reset login keychain): keep it safe; a password manager is ideal."
)

# D61: before an account is removed.
REMOVE_WARNING = (
    "This deletes the account's fetched reports and its record of what was exported to "
    "Xero. Adding it back starts again from the first fetch."
)

# D62: before the store is set aside for a new one.
START_OVER_WARNING = (
    "This sets the store aside, renamed with '(password forgotten <date>)', and makes a new, "
    "empty one. Nothing is deleted: the old password still opens the old store."
)

# D73: before a range already exported is exported again.
REPEAT_WARNING = (
    "{currencies} exported before from {start}: importing it again would put those lines "
    "into Xero twice."
)

# D73: the first run's optional balance.
XERO_BALANCE_HINT = (
    "Xero's balance on that date checks the start against IBKR: recommended, and may be "
    "left blank."
)

# D9: an expired or replaced token, and what the token can do.
TOKEN_HINT = (
    "The Flex token comes from Client Portal: Settings, Account Reports, Flex Web Service. "
    "It can only fetch reports."
)
