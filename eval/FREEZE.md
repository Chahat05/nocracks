# Freeze log

## Freeze 1 (before held-out 1)
- commit cb10564, rules in src/nocracks/{match,monitors}.py and referral_status.sql
- held-out 1 = seeds 101-105 with quirks the dev set never had: nicknames (generator knows ~2x the nicknames the matcher does), hyphenated surnames with one half on the fax, day/month swapped birth dates
- sha256:
  cfa431ce6f16b6005fbda0ea8b067dc632504587f0c68733dee8d3bd488dca94  src/nocracks/__init__.py
  aa977820e752e77b1b3bf1cc101b9f642a4f59da3b29b09a913e7f1a38e7f8dc  src/nocracks/cli.py
  3824905f29d8410ca91261ab87a06d2d0e7ec498b20f830fed6e11b948fad617  src/nocracks/evaluate.py
  ac3693f43f4c52d4064fb8ffe83933b76ba2fa76ed07cbed78e4a59a7f3f4268  src/nocracks/ingest.py
  32f5b2e107b8529b5229fb77e768ac79b2afd5bd46e2c39c918139ba7dde37ad  src/nocracks/match.py
  02b32454f70fac3bf647ea86fd0419001f3367918d0dcf478c958ff500e1cd93  src/nocracks/monitors.py
  110ab75e707f51e82590f840a81d7d4af75de55a96741fd3bd38e04bb9e2d6c9  src/nocracks/reconcile.py
  0e50cfb203f0c00a7dbdb93e663815db95163692ed31ba2098e53e07c19ea870  src/nocracks/synth.py
  717cc03ee351d9759fa1bedeeeb5e889002cbb83f97eb00d37b057c7483a57ef  src/nocracks/referral_status.sql

## Freeze 2 (before held-out 2)
- commit 367400c. Changes after held-out 1: last-name compare also tries each half of a hyphenated surname (x0.95); link a clear winner (score >= 0.72 and 0.25 ahead of the next); review band starts at 0.55 instead of 0.62 so a near miss is not called lost.
- held-out 2 = seeds 201-205, same quirks, generated for the first time after this commit.
- sha256:
  cfa431ce6f16b6005fbda0ea8b067dc632504587f0c68733dee8d3bd488dca94  src/nocracks/__init__.py
  aa977820e752e77b1b3bf1cc101b9f642a4f59da3b29b09a913e7f1a38e7f8dc  src/nocracks/cli.py
  3824905f29d8410ca91261ab87a06d2d0e7ec498b20f830fed6e11b948fad617  src/nocracks/evaluate.py
  ac3693f43f4c52d4064fb8ffe83933b76ba2fa76ed07cbed78e4a59a7f3f4268  src/nocracks/ingest.py
  a06fcec9a8319fad3ae37c7d3e57539adf7555052ab98b390380703419215466  src/nocracks/match.py
  02b32454f70fac3bf647ea86fd0419001f3367918d0dcf478c958ff500e1cd93  src/nocracks/monitors.py
  110ab75e707f51e82590f840a81d7d4af75de55a96741fd3bd38e04bb9e2d6c9  src/nocracks/reconcile.py
  0e50cfb203f0c00a7dbdb93e663815db95163692ed31ba2098e53e07c19ea870  src/nocracks/synth.py
  717cc03ee351d9759fa1bedeeeb5e889002cbb83f97eb00d37b057c7483a57ef  src/nocracks/referral_status.sql

## Round 2 (after held-out 2, from the demo world, seed 7)
- Time zone check: "a quarter of starts before 6am or after 9pm" became "outside 7am-7pm" clinic time. Display only: link scores above 1.0 (phone/zip bonus) print as 1.00.
- Held-out first-run files were not touched.
