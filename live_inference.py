#!/usr/bin/env python3
"""Directional ML inference remains disabled until a validated replacement model exists."""
def authorize_candidate(candidate, validation):
    return candidate if validation.get("passed") is True and candidate in ("LONG", "SHORT", "WAIT") else "WAIT"

def main():
    raise SystemExit(
        "Directional ML inference is disabled. "
        "Train and independently validate a model with 15m native candles plus UTC 4H/1D aggregates only."
    )

if __name__ == "__main__":
    main()
