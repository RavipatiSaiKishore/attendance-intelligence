"""Strict parsing for untrusted provider JSON envelopes."""

import json


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Invalid JSON constant.")


def decode_provider_json(data):
    return json.loads(data, object_pairs_hook=_unique_keys, parse_constant=_reject_constant)
