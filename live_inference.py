#!/usr/bin/env python3
"""Legacy 5m-trained inference is retired during the 15m strategy migration."""
def authorize_candidate(candidate, validation):
    return candidate if validation.get("passed") is True and candidate in ("LONG", "SHORT", "WAIT") else "WAIT"

def main():
    raise SystemExit(
        "Legacy AI inference disabled: it was trained on 5m candle inputs. "
        "Rebuild and validate a model with 15m native candles plus UTC 4H/1D aggregates only."
    )

if __name__ == "__main__":
    main()
