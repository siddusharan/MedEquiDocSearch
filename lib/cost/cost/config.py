"""Price-specific configuration. Shared settings (DB_DSN, SHARED_HTTP_HEADERS,
OPENFDA_API_KEY) live in common.config -- this module only holds constants
specific to price discovery/scoring.
"""

# Devices at this cost are treated as "not yet priced."
PLACEHOLDER_COST = 111.11

# Below this match score, a Tier A (distributor) hit is probably the wrong
# product, so it's worth spending a slower, paced Tier B web search too.
TIER_B_TRIGGER = 80.0

# Below this score, treat "found a candidate" the same as "found nothing" --
# don't write it to staging as a priced 'low' row. Empirically set at the
# natural break in a real 601-device rescore's score distribution: the
# 35-49 range is dominated by score_match's own deliberate 49.0 hard-cap
# (a real name/number match with an explicit, specific disqualifying
# reason -- category/size/pack mismatch -- genuinely useful for review).
# Below ~35, candidates had no real product-identity signal at all (e.g.
# "The Lumbar Spine" matched to an unrelated device purely via a shared
# generic word) -- recording those as a priced row is worse than
# recording no price found, since it looks like a price was found at all.
MIN_ACCEPTABLE_SCORE = 35.0
