# Eval report

Truth comes from the generator (`src/nocracks/synth.py`): each referral's real outcome as of the
end of the window, the EHR patient it really is, and the planted feed faults. `python
eval/run_eval.py <set>` regenerates the worlds and scores them.

## Metrics

- **lost referrals called / right**: referrals called `never_scheduled`, and how many really were.
- **held back**: really-lost referrals called `unknown_feed_issue` because their feed was unhealthy
  after intake. Not counted as wrong, not counted as caught.
- **recall when judged**: lost referrals caught out of those not held back.
- **link precision / recall**: auto-links to the right EHR patient, out of links made / out of
  referrals whose patient exists in that EHR. Review-queue links are neither.
- **feed faults**: an alert of the right kind on the right system on the planted day (or one feed
  day late, reported separately). Any other alert is a false alarm.

## Runs

| set | lost called | right | held back | recall when judged | accuracy when called | link P / R | review | faults | late | false alarms |
|---|---|---|---|---|---|---|---|---|---|---|
| dev (after round 2) | 191 | 191 | 187 | 100% | 99.9% | 100% / 99.9% | 5 | 18/18 | 0 | 0 |
| held-out 1 first run (freeze 1) | 253 | 252 | 151 | 100% | 99.6% | 100% / 97.7% | 36 | 20/20 | 1 | 0 |
| held-out 1 after round 1+2 (no longer unseen) | 252 | 252 | 151 | 100% | 99.7% | 100% / 99.7% | 10 | 20/20 | 0 | 0 |
| held-out 2 first run (freeze 2) | 170 | 170 | 211 | 100% | 99.7% | 100% / 99.7% | 8 | 19/19 | 1 | 1 |
| held-out 2 after round 2 (no longer unseen) | 170 | 170 | 211 | 100% | 99.7% | 100% / 99.7% | 8 | 19/19 | 0 | 1 |

## Rounds

1. **After held-out 1.** Of the 33 review cases whose patient was in the EHR, 26 had a swapped
   day/month DOB with the right patient far ahead (about 0.76 vs 0.40) and 10 had a hyphenated
   surname with one half on the fax (some had both). One wrong lost call: hyphenated surname + nickname outside the matcher's table + swapped
   DOB scored 0.61, under the 0.62 review line, so the patient was treated as not in the EHR.
   Fixes: compare each half of a hyphenated surname (x0.95), link a clear winner (>= 0.72 and 0.25
   ahead), review band from 0.55. Frozen as freeze 2 before held-out 2 existed.
2. **After held-out 2, found on the demo world (seed 7, not a held-out seed).** The time zone
   check fired a day late because it required a quarter of starts before 6am or after 9pm clinic
   time; a 5 hour shift of 8am-5pm clinics only puts about a third there and noise pushed it under.
   Changed to outside 7am-7pm. This came after both held-out runs, so the first-run rows above are
   the ones to quote.

## Known errors left

- Held-out 2: 2 `booked` calls were really `cancelled_not_rebooked`; the cancellation sat in a
  window where the feed was stale or the status column was renamed. Positive calls are not yet
  held back on unhealthy feeds.
- Held-out 2: 1 false `volume_drop` on a quiet last day.
