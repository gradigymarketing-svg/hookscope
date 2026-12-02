# hookscope

Find the hooks and content patterns that perform **stably**, not just virally. Python stdlib only, no installs.

Most posts land near an account's own baseline; a few flukes drag the averages. "Top posts by views" therefore teaches the wrong lessons. hookscope measures each post against its own account's baseline and asks whether a pattern beats it reliably, across time, across accounts, without leaning on a few outliers, and on later data it never saw.

## Quick start

```
python3 hookscope.py demo --out demo_posts.csv      # SYNTHETIC data with planted patterns
python3 hookscope.py study    demo_posts.csv        # STABLE / SPIKY / AVOID patterns
python3 hookscope.py validate demo_posts.csv        # discover on early data, test on later data
python3 hookscope.py hooks    demo_posts.csv        # hook extractor: top hooks and shared openers
python3 hookscope.py audit    demo_posts.csv --account demo_account_01
python3 -m unittest discover -s tests
```

## Important: what is real and what is not

- The bundled demo data is **synthetic**. The numbers are invented; the demo only proves the engine recovers patterns that were planted (a stable lift, a spiky one, one that decays over time, one that is reliably weak).
- hookscope does **not** ship with findings about real Instagram. Real conclusions need real data: your own export, or public posts of Business/Creator accounts via the official API (`fetch`).
- The hook taxonomy is a starting set of regex rules (English plus common Hinglish markers) based on widely used hook formats. It will misclassify some posts. Edit `_RULES_SRC` to suit your niche.
- Correlation is not causation. A STABLE pattern means "posts with this pattern have reliably beaten their account's baseline in this data", not "this causes reach".

## Demo (synthetic data, 20 accounts)

`examples/demo_posts.csv` holds 1,000 **synthetic** posts from 20 invented accounts (`demo_account_01` to `_20`). They are not real creators and the numbers are not real results. The data was generated with known planted effects so you can see whether the engine finds them:

| Planted effect | What the engine said |
|---|---|
| Numbered hooks ("3 mistakes killing your reach"): steady +25% | STABLE, 1.34x median, held on later data (1.27x then 1.49x) |
| Contrarian hooks: rare 8x spikes, otherwise slightly below normal | SPIKY, median 1.01x |
| Pain-point hooks: worked early, faded later | Not STABLE; failed the hold-out (1.21x then 0.72x) |
| Story openers: 20% below normal | AVOID, 0.70x |

Not everything it reports is right. In this run `weekday:Mon` was flagged AVOID even though no weekday effect was planted. The tool tests about 29 patterns at once, so a few false alarms are expected, which is why `validate` exists. Treat verdicts as leads to confirm, not facts.

Reproduce it:

```
python3 hookscope.py study    examples/demo_posts.csv
python3 hookscope.py validate examples/demo_posts.csv
python3 hookscope.py hooks    examples/demo_posts.csv --top 8
python3 hookscope.py audit    examples/demo_posts.csv --account demo_account_05
```

Saved outputs are in `examples/` (`study_output.txt`, `validate_output.txt`, `hooks_output.txt`, `audit_output.txt`).

## Input CSV

Required: `account,timestamp`. Optional: `post_id,url,format,duration_sec,caption,hook_text,views,likes,comments,shares,saves`.
The hook is `hook_text` if given, else the first sentence of the caption. Metric `auto` uses views if most rows have them, else engagement (likes+comments+shares+saves). Each account+format needs 6+ scored posts.

## Method

1. **Lift** = post metric / median of the account's *other* posts of the same format (leave-one-out). This removes account size and format effects.
2. **Labels** per post: hook types, hook length, format, duration bucket, caption length, CTA (send/save), weekday, daypart, language.
3. **Per pattern**: median lift with a bootstrap 90% interval; win probability (chance a pattern post beats a non-pattern post, which acts as the control group against survivorship bias); hit rate (lift >= 1.5x); share of total lift held by the top 10% of its posts; consistency across 4 time windows and across accounts.
4. **Verdicts**: STABLE needs n >= 30, interval above 1.0, win prob >= 0.55, >= 3 of 4 windows evaluable with >= 75% above 1.0, top-10% share <= 45%, and (with 3+ accounts) >= 60% of accounts above 1.0. AVOID is the mirror image. SPIKY means a good mean carried by outliers or an interval that includes 1.0. These thresholds are heuristics, not laws; they are in `Config`.
5. **validate** fits on the earliest 70% of the timeline and checks STABLE patterns on the latest 30%, next to "naive" picks (top hook types by raw average lift) for comparison. Testing many patterns produces false positives; the hold-out is the safeguard.
6. **audit** compares one account to its peers: pattern usage gaps, hook mix, cadence, longest silence, best and weakest posts.

On the synthetic demo (608 posts, 12 accounts), the engine marks the planted stable pattern STABLE and it holds out of sample, marks the planted weak pattern AVOID, and does not call the spiky or decaying patterns stable; naive picks by average fail the hold-out more often than not. That demonstrates the method, not any real-world effect.

## Getting real data

`fetch` uses Instagram's official Graph API **Business Discovery** endpoint. You need an Instagram professional account connected to a Meta app and an access token. Targets must be public Business/Creator accounts. It returns caption, timestamp, public like/comment counts and view counts where available. It does not return reach, saves, sends or retention.

```
export IG_ACCESS_TOKEN=...            # never pass tokens on the command line
python3 hookscope.py fetch --ig-user-id 1784... --accounts brand_a,brand_b --limit 100 --out posts.csv
```

The fetcher is covered by a mocked unit test only; it has not been run against the live API. Check Meta's current docs for field names and versions. Do not scrape Instagram; that breaches its terms. Use data you are entitled to use.

## Reading the evidence

Public figures on virality: a large study of 4.5M posts reported most posts perform near baseline and only a small share reach 2x (neilpatel.com/marketing-stats/content-viral-rate). Reel length, frequency and format studies from Socialinsider, Buffer and Emplifi are useful context but are averages across accounts, which is why hookscope compares each account with itself.

MIT licensed.
