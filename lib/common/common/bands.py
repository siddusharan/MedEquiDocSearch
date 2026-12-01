"""
Generic score(0-100) -> confidence-label banding, shared by every scorer
(cost.matching.scoring.score_match, images_documents' device-confirmation
score). address/ doesn't use this today (it hand-rolls its own
confidence_for_method banding in extraction/contact.py, based on extraction
method rather than a numeric score), but the shape is identical on purpose
in case that ever gets unified.
"""

CONFIDENCE_BANDS = [
    (80, "high"),   # auto-approvable candidate, still logged for audit
    (55, "medium"), # needs human review
    (0, "low"),     # likely wrong product, flag/skip
]


def confidence_band(score):
    for threshold, label in CONFIDENCE_BANDS:
        if score >= threshold:
            return label
    return "low"
