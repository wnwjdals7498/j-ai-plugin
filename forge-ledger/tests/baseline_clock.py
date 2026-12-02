"""Run baseline tests with a fixed UTC clock before importing ledger."""

import datetime
import os
import unittest

_original_datetime = datetime.datetime
_original_date = datetime.date
_fixed_now = _original_datetime.fromisoformat(os.environ["FORGE_BASELINE_NOW"])


class _DateTimeMeta(type):
    def __instancecheck__(cls, instance):
        return isinstance(instance, _original_datetime)


class _DateMeta(type):
    def __instancecheck__(cls, instance):
        return isinstance(instance, _original_date)


class _FixedDateTime(_original_datetime, metaclass=_DateTimeMeta):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return _fixed_now.astimezone().replace(tzinfo=None)
        return _fixed_now.astimezone(tz)


class _FixedDate(_original_date, metaclass=_DateMeta):
    @classmethod
    def today(cls):
        return _fixed_now.astimezone().date()


datetime.datetime = _FixedDateTime
datetime.date = _FixedDate

if __name__ == "__main__":
    unittest.main(module="tests.test_baseline")
