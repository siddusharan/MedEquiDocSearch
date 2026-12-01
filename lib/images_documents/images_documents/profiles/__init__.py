"""
Registers every concrete vendor profile -- Tier 1 (OemApiProfile, JSON
search API) and Tier 2 (OemCrawlProfile, HTML crawl) alike -- into the
one shared oem_api_profile.PROFILES registry on import. Adding a new
vendor means writing one new profiles/<vendor>.py module (see
baxter.py/siemens.py for the Tier 1 shape, grason_stadler.py for Tier 2)
and one import+registration line here -- no new CLI scripts required
either way, since scripts/verify_oem_matches.py dispatches on the
profile's own type and scripts/download_scan_upload_oem_matches.py's
Stage 2 is duck-typed against both profile shapes already.
"""
from images_documents.oem_api_profile import PROFILES
from images_documents.profiles.acuitive import PROFILE as _ACUITIVE_PROFILE
from images_documents.profiles.adhezion_biomedical import PROFILE as _ADHEZION_BIOMEDICAL_PROFILE
from images_documents.profiles.advanced_orthopaedic_solutions import PROFILE as _ADVANCED_ORTHOPAEDIC_SOLUTIONS_PROFILE
from images_documents.profiles.alimed import PROFILE as _ALIMED_PROFILE
from images_documents.profiles.american_orthodontics import PROFILE as _AMERICAN_ORTHODONTICS_PROFILE
from images_documents.profiles.atos_medical import PROFILE as _ATOS_MEDICAL_PROFILE
from images_documents.profiles.baxter import PROFILE as _BAXTER_PROFILE
from images_documents.profiles.baylis_medtech import PROFILE as _BAYLIS_MEDTECH_PROFILE
from images_documents.profiles.beckman_coulter import PROFILE as _BECKMAN_COULTER_PROFILE
from images_documents.profiles.bone_index import PROFILE as _BONE_INDEX_PROFILE
from images_documents.profiles.forbes_aac import PROFILE as _FORBES_AAC_PROFILE
from images_documents.profiles.ultradent import PROFILE as _ULTRADENT_PROFILE
from images_documents.profiles.united_orthopedic import PROFILE as _UNITED_ORTHOPEDIC_PROFILE
from images_documents.profiles.winter_innovations import PROFILE as _WINTER_INNOVATIONS_PROFILE
from images_documents.profiles.boston_scientific import PROFILE as _BOSTON_SCIENTIFIC_PROFILE
from images_documents.profiles.cefaly import PROFILE as _CEFALY_PROFILE
from images_documents.profiles.cepheid import PROFILE as _CEPHEID_PROFILE
from images_documents.profiles.cochlear import PROFILE as _COCHLEAR_PROFILE
from images_documents.profiles.corin import PROFILE as _CORIN_PROFILE
from images_documents.profiles.creo_medical import PROFILE as _CREO_MEDICAL_PROFILE
from images_documents.profiles.crest_healthcare import PROFILE as _CREST_HEALTHCARE_PROFILE
from images_documents.profiles.flower_orthopedics import PROFILE as _FLOWER_ORTHOPEDICS_PROFILE
from images_documents.profiles.coopersurgical import PROFILE as _COOPERSURGICAL_PROFILE
from images_documents.profiles.dentium import PROFILE as _DENTIUM_PROFILE
from images_documents.profiles.dentsply import PROFILE as _DENTSPLY_PROFILE
from images_documents.profiles.ge_healthcare import PROFILE as _GE_HEALTHCARE_PROFILE
from images_documents.profiles.grason_stadler import PROFILE as _GRASON_STADLER_PROFILE
from images_documents.profiles.jace_medical import PROFILE as _JACE_MEDICAL_PROFILE
from images_documents.profiles.ki_mobility import PROFILE as _KI_MOBILITY_PROFILE
from images_documents.profiles.lifeaire import PROFILE as _LIFEAIRE_PROFILE
from images_documents.profiles.med_el import PROFILE as _MED_EL_PROFILE
from images_documents.profiles.micro_tech import PROFILE as _MICRO_TECH_PROFILE
from images_documents.profiles.midmark import PROFILE as _MIDMARK_PROFILE
from images_documents.profiles.philips import PROFILE as _PHILIPS_PROFILE
from images_documents.profiles.qiagen import PROFILE as _QIAGEN_PROFILE
from images_documents.profiles.seno_medical import PROFILE as _SENO_MEDICAL_PROFILE
from images_documents.profiles.siemens import PROFILE as _SIEMENS_PROFILE
from images_documents.profiles.smith_nephew import PROFILE as _SMITH_NEPHEW_PROFILE
from images_documents.profiles.sunset_healthcare import PROFILE as _SUNSET_HEALTHCARE_PROFILE
from images_documents.profiles.sterngold import PROFILE as _STERNGOLD_PROFILE
from images_documents.profiles.merit import PROFILE as _MERIT_PROFILE
from images_documents.profiles.varex_imaging import PROFILE as _VAREX_IMAGING_PROFILE
from images_documents.profiles.young_innovations import PROFILE as _YOUNG_INNOVATIONS_PROFILE
from images_documents.profiles.zimmer import PROFILE as _ZIMMER_PROFILE

PROFILES[_BAXTER_PROFILE.name] = _BAXTER_PROFILE
PROFILES[_ADHEZION_BIOMEDICAL_PROFILE.name] = _ADHEZION_BIOMEDICAL_PROFILE
PROFILES[_ADVANCED_ORTHOPAEDIC_SOLUTIONS_PROFILE.name] = _ADVANCED_ORTHOPAEDIC_SOLUTIONS_PROFILE

# Registers 291 more vendors (the 2026-09-01/02 Tier 2 sitemap-crawl batch
# scan's confirmed hits) from a config table, not 291 more files here --
# see profiles/tier2_batch_profiles.py's own docstring.
from images_documents.profiles import tier2_batch_profiles  # noqa: E402,F401
# Registers 102 more vendors (the 2026-09-22 Tier 2 gap-fill scan's
# reviewed, confirmed hits among the 746 TIER 2 CANDIDATE OEMs the
# original batch scan above never touched) from a config table -- see
# profiles/tier2_gap_fill_profiles.py's own docstring.
from images_documents.profiles import tier2_gap_fill_profiles  # noqa: E402,F401
# Registers 172 more vendors (the 2026-09-21 bulk WordPress wp/v2/media
# scan's confirmed live hits) from a config table -- see
# profiles/wordpress_batch_profiles.py's own docstring.
from images_documents.profiles import wordpress_batch_profiles  # noqa: E402
PROFILES.update(wordpress_batch_profiles.PROFILES)
PROFILES[_SIEMENS_PROFILE.name] = _SIEMENS_PROFILE
PROFILES[_SENO_MEDICAL_PROFILE.name] = _SENO_MEDICAL_PROFILE
PROFILES[_GRASON_STADLER_PROFILE.name] = _GRASON_STADLER_PROFILE
PROFILES[_PHILIPS_PROFILE.name] = _PHILIPS_PROFILE
PROFILES[_ALIMED_PROFILE.name] = _ALIMED_PROFILE
PROFILES[_STERNGOLD_PROFILE.name] = _STERNGOLD_PROFILE
PROFILES[_SMITH_NEPHEW_PROFILE.name] = _SMITH_NEPHEW_PROFILE
PROFILES[_SUNSET_HEALTHCARE_PROFILE.name] = _SUNSET_HEALTHCARE_PROFILE
PROFILES[_DENTSPLY_PROFILE.name] = _DENTSPLY_PROFILE
PROFILES[_COCHLEAR_PROFILE.name] = _COCHLEAR_PROFILE
PROFILES[_COOPERSURGICAL_PROFILE.name] = _COOPERSURGICAL_PROFILE
PROFILES[_ATOS_MEDICAL_PROFILE.name] = _ATOS_MEDICAL_PROFILE
PROFILES[_MIDMARK_PROFILE.name] = _MIDMARK_PROFILE
PROFILES[_BAYLIS_MEDTECH_PROFILE.name] = _BAYLIS_MEDTECH_PROFILE
PROFILES[_BECKMAN_COULTER_PROFILE.name] = _BECKMAN_COULTER_PROFILE
PROFILES[_BOSTON_SCIENTIFIC_PROFILE.name] = _BOSTON_SCIENTIFIC_PROFILE
PROFILES[_MICRO_TECH_PROFILE.name] = _MICRO_TECH_PROFILE
PROFILES[_QIAGEN_PROFILE.name] = _QIAGEN_PROFILE
PROFILES[_CORIN_PROFILE.name] = _CORIN_PROFILE
PROFILES[_CEPHEID_PROFILE.name] = _CEPHEID_PROFILE
PROFILES[_CEFALY_PROFILE.name] = _CEFALY_PROFILE
PROFILES[_GE_HEALTHCARE_PROFILE.name] = _GE_HEALTHCARE_PROFILE
PROFILES[_DENTIUM_PROFILE.name] = _DENTIUM_PROFILE
PROFILES[_CREO_MEDICAL_PROFILE.name] = _CREO_MEDICAL_PROFILE
PROFILES[_CREST_HEALTHCARE_PROFILE.name] = _CREST_HEALTHCARE_PROFILE
PROFILES[_FLOWER_ORTHOPEDICS_PROFILE.name] = _FLOWER_ORTHOPEDICS_PROFILE
PROFILES[_KI_MOBILITY_PROFILE.name] = _KI_MOBILITY_PROFILE
PROFILES[_LIFEAIRE_PROFILE.name] = _LIFEAIRE_PROFILE
PROFILES[_MED_EL_PROFILE.name] = _MED_EL_PROFILE
PROFILES[_BONE_INDEX_PROFILE.name] = _BONE_INDEX_PROFILE
PROFILES[_FORBES_AAC_PROFILE.name] = _FORBES_AAC_PROFILE
PROFILES[_AMERICAN_ORTHODONTICS_PROFILE.name] = _AMERICAN_ORTHODONTICS_PROFILE
PROFILES[_ULTRADENT_PROFILE.name] = _ULTRADENT_PROFILE
PROFILES[_ACUITIVE_PROFILE.name] = _ACUITIVE_PROFILE
PROFILES[_JACE_MEDICAL_PROFILE.name] = _JACE_MEDICAL_PROFILE
PROFILES[_UNITED_ORTHOPEDIC_PROFILE.name] = _UNITED_ORTHOPEDIC_PROFILE
PROFILES[_WINTER_INNOVATIONS_PROFILE.name] = _WINTER_INNOVATIONS_PROFILE
PROFILES[_ZIMMER_PROFILE.name] = _ZIMMER_PROFILE
PROFILES[_YOUNG_INNOVATIONS_PROFILE.name] = _YOUNG_INNOVATIONS_PROFILE
PROFILES[_MERIT_PROFILE.name] = _MERIT_PROFILE
PROFILES[_VAREX_IMAGING_PROFILE.name] = _VAREX_IMAGING_PROFILE
