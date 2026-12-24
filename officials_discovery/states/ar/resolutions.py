"""Disagreements a person looked into. Every entry names its source.

An entry applies only while a source still gives the outdated name; the run says
when one is no longer needed.
"""

from __future__ import annotations

from officials_discovery.model import Resolution
from officials_discovery.text import source
from shared.state_officials import StateOfficeKind as K

_ASSESSORS = source(
    "Arkansas Assessment Coordination Division: county assessors",
    "https://www.dfa.arkansas.gov/office/arkansas-assessment-coordination-division/county-officials/",
)

RESOLUTIONS = (
    # Misspelled by the Association of Arkansas Counties; the state's list has the usual spelling.
    Resolution("ar/drew-county", K.ASSESSOR, "Cheri Adock", "Cheri Adcock", _ASSESSORS),
    Resolution("ar/madison-county", K.ASSESSOR, "Christal Odgen", "Christal Ogden", _ASSESSORS),
    # Appointed on August 4, 2026; the association's page still named the predecessor on 2026-12-22.
    Resolution(
        "ar/judicial-circuit-4",
        K.PROSECUTOR,
        "Brandon Carter",
        "Charles Duell",
        source(
            "Governor of Arkansas: appointments, August 2026",
            "https://governor.arkansas.gov/news_post/governor-sanders-announces-appointment-3/",
        ),
        elected=False,
    ),
    # Resigned on November 2, 2026; the quorum court appointed the chief deputy on December 1.
    Resolution(
        "ar/boone-county",
        K.ASSESSOR,
        "Brandi Diffey",
        "Brandi Kernodle",
        source("Boone County: Assessor", "https://www.boonecountyar.com/assessor"),
        elected=False,
    ),
    # Resigned on October 31, 2026 but stayed on the November ballot.
    Resolution(
        "ar/tuckerman",
        K.MAYOR,
        "Zack Graham",
        None,
        source(
            "KATV: Arkansas mayoral races head to runoffs",
            "https://katv.com/news/local/arkansas-mayoral-races-head-to-runoffs-in-jacksonville-stuttgart-helena-west-helena",
        ),
    ),
)
