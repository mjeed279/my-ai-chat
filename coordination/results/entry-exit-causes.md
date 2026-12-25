# Entry and exit over 5 s: every stress session, one by one (2026-12-24)

Simulation only (`tests/trading/storm.py --closer`, 306 sessions with entries, about 0.42 s a request; the paper broker takes 0.14 s). Before: code 2addd2a. A pass here proves nothing about the broker.

## Root causes

**Entry (24 with \`--hard\`).** The base is the same in all: Alpaca's own stop sleeps until the entry is complete, so a part stays bare until five requests one after the other have worked. On top of it:

1. *Our waiting* (14, 26, 91): the time the entry itself took to send was not counted, and the wait for the rest was too long for a slow broker. **Removed**: one clock from the moment of sending.
2. *A yes that was none* (13): an empty 200 counted as a cancelled order. **Removed**: only 204, 404 or 422 count, and the cancel is repeated every second while the order still works.
3. *One bad answer threw everything away* (11, 113, 123, 290): the position was asked once; after a bad answer all was read again, or nothing for 5 s. **Removed**: asked again at once; the next look comes after 1 s.
4. *An unneeded question* (28, 33, 255, 259, 322): waiting for the end of the sleeping stop. **Removed**: with its entry ended it never wakes; the position is asked for after its cancel.
5. *The connection itself* (1, 18, 102, 111, 208, 217, 240, 241, 295, 300, 319): too many of the five requests fail. **Not removable by a client.** 1, 18, 295 and others gained from 1-4.

**Exit (49 with \`--near\`: 48 at the exit, 266 in between).** One cause in every one: with the price within 0.05% of the stop, the stop was cancelled and a market order had to fill (3 or 25 s in these sessions). **Removed**: the stop is watched for 20 s, then moved like any other, never taken away. This gives up a precaution: it relies on what Alpaca paper showed in 13 of 13 moves in mid-fill.

**Another one, seen while looking (279 with \`--near\` and without):** the runner dies right after sending the entry; nobody places a stop for 43.5 s. The closer looks every 10 s and acts after 45 s. **Open.**

## Entry, `--hard`

| seed | faults | before, s | cause | now, s |
|---|---|---|---|---|
| 1 | 15.0% | 6.751 | two processes, stop order answered late: 3 of 15 failed | 5.439 **over** |
| 11 | 40.0% | 5.623 | position answer unusable: the whole look at the broker was repeated | 4.001 |
| 13 | 15.0% | 14.594 | cancel answered by an empty 200, never reached the broker, not sent again | 4.034 |
| 14 | 1.0% | 5.727 | one failed look: waited too long for so slow a broker | 4.383 |
| 18 | 5.0% | 6.471 | entry answer lost, looked up | 3.874 |
| 26 | 0.2% | 5.051 | no fault at all: waited too long for so slow a broker | 4.419 |
| 28 | 15.0% | 5.376 | failed answers on the sleeping stop and the position | 4.056 |
| 33 | 15.0% | 5.608 | three failed answers, two on the sleeping stop | 4.968 |
| 91 | 15.0% | 5.024 | no fault at all: waited too long for so slow a broker | 5.177 **over** |
| 102 | 40.0% | 5.142 | first two looks failed | 4.369 |
| 111 | 40.0% | 8.075 | 7 of 18 requests failed | 5.695 **over** |
| 113 | 40.0% | 5.97 | three unusable answers in a row, then the whole look | 5.938 **over** |
| 123 | 15.0% | 5.009 | first look failed, position answer unusable | 4.771 |
| 208 | 40.0% | 12.519 | 12 of 21 requests failed | 9.027 **over** |
| 217 | 40.0% | 5.9 | 4 of 12 requests failed | 8.676 **over** |
| 240 | 40.0% | 6.923 | 6 of 14 requests failed | 6.286 **over** |
| 241 | 40.0% | 6.254 | 6 of 15 requests failed | 5.926 **over** |
| 255 | 15.0% | 5.081 | cancel of the sleeping stop failed once | 5.023 **over** |
| 259 | 15.0% | 5.555 | failed answers after the cancel and on the sleeping stop | 4.334 |
| 290 | 15.0% | 8.883 | position answer unusable, next look only after 5 s | 4.883 |
| 295 | 5.0% | 5.473 | failed answers before and after the cancel | 3.667 |
| 300 | 40.0% | 6.548 | 5 of 14 requests failed | 5.015 **over** |
| 319 | 15.0% | 5.732 | 4 of 13 requests failed | 3.068 |
| 322 | 15.0% | 5.204 | cancel of the sleeping stop failed twice | 3.946 |

Now over 5 s: 10 of 306 with `--hard` (1, 91, 111, 113, 208, 217, 240, 241, 255, 300), 12 with `--near` and without either (also 102, 259, 279, 316).

## Exit, `--near`

| seed | faults | fill of the market order, s | exit before, s | exit now, s |
|---|---|---|---|---|
| 0 | 5.0% | 25 | 26.707 | 0.0 |
| 8 | 15.0% | 25 | 27.118 | 0.0 |
| 9 | 1.0% | 25 | 27.858 | 0.0 |
| 20 | 15.0% | 3 | 6.123 | 0.0 |
| 31 | 1.0% | 25 | 26.514 | 0.0 |
| 38 | 0.2% | 25 | 27.605 | 0.0 |
| 43 | 15.0% | 25 | 27.572 | 0.0 |
| 45 | 5.0% | 25 | 27.836 | 0.0 |
| 57 | 40.0% | 25 | 28.115 | 0.0 |
| 59 | 5.0% | 25 | 27.505 | 0.0 |
| 61 | 1.0% | 3 | 5.029 | 0.0 |
| 72 | 0.2% | 25 | 28.134 | 0.0 |
| 82 | 0.2% | 3 | 5.021 | 0.0 |
| 86 | 1.0% | 25 | 27.739 | 0.0 |
| 91 | 15.0% | 25 | 26.575 | 0.0 |
| 98 | 5.0% | 25 | 27.306 | 0.0 |
| 101 | 1.0% | 25 | 26.59 | 0.0 |
| 105 | 1.0% | 25 | 27.242 | 0.0 |
| 107 | 1.0% | 25 | 26.832 | 0.0 |
| 118 | 40.0% | 3 | 5.749 | 0.0 |
| 128 | 5.0% | 25 | 26.339 | 0.0 |
| 129 | 0.2% | 25 | 26.739 | 0.0 |
| 139 | 0.2% | 25 | 27.661 | 0.0 |
| 140 | 15.0% | 25 | 26.946 | 0.0 |
| 163 | 5.0% | 25 | 27.471 | 0.0 |
| 165 | 40.0% | 3 | 11.606 | 0.0 |
| 166 | 5.0% | 25 | 27.625 | 0.0 |
| 169 | 5.0% | 25 | 27.289 | 0.0 |
| 176 | 0.2% | 3 | 5.066 | 0.0 |
| 185 | 40.0% | 25 | 28.901 | 0.0 |
| 187 | 40.0% | 25 | 27.703 | 0.0 |
| 190 | 40.0% | 25 | 28.508 | 0.0 |
| 199 | 1.0% | 25 | 27.13 | 0.0 |
| 202 | 5.0% | 25 | 27.281 | 0.0 |
| 204 | 5.0% | 25 | 26.808 | 0.0 |
| 209 | 40.0% | 3 | 5.418 | 0.0 |
| 218 | 1.0% | 25 | 26.786 | 0.0 |
| 227 | 15.0% | 3 | 5.014 | 0.0 |
| 231 | 5.0% | 25 | 27.101 | 0.0 |
| 234 | 15.0% | 25 | 26.735 | 0.0 |
| 239 | 5.0% | 25 | 27.227 | 0.0 |
| 243 | 5.0% | 25 | 25.871 | 0.0 |
| 255 | 15.0% | 3 | 5.951 | 0.0 |
| 266 | 0.2% | 0 | 9.32 | 0.0 |
| 271 | 5.0% | 25 | 27.066 | 0.0 |
| 275 | 5.0% | 25 | 27.904 | 0.0 |
| 277 | 0.2% | 25 | 26.897 | 0.0 |
| 309 | 1.0% | 25 | 27.51 | 0.0 |
| 319 | 15.0% | 25 | 27.17 | 0.0 |
