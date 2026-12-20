# Carry tilt (FX swap filter)

**Evidence:** Moderate (as a filter only)

## What it does
Not a strategy on its own. When another strategy suggests an FX trade, checks the overnight swap: if the trade would earn swap its confidence goes up a little; if it would pay a lot, down a little.

## When it works
Holding FX trades for days or weeks in high/low interest-rate pairs.

## When it fails
Short trades (swap hardly matters) and carry crashes in panics.

## Evidence
The carry trade is a long-documented FX return source, but with crash risk; at retail sizes it rarely decides a trade.

## What to expect
A small nudge only. Never trades by itself.

All built-in strategies trade on paper only until the validation lab (T14) approves them on your own data and costs.
