"""
Config-table registration for the 102 Tier 2 vendors confirmed real by the
2026-09-22 gap-fill scan (scripts/tier2_batch_scan_concurrent.py) -- the same
shared OemCrawlProfile factory as tier2_batch_profiles.py
(sitemap_crawl_profile.py's make_sitemap_profile), scoped to the 746 TIER 2
CANDIDATE one-time-buy OEMs the original 2026-09-01/02 tier2_batch_scan.py run
never scanned (per CLAUDE.md's >3-duplication rule, same config-table shape as
tier2_batch_profiles.py rather than 102 hand-written per-vendor modules).

Provenance: results/tier2_batch_checkpoint.jsonl (this run's HIT verdicts,
filtered to oem_ids in results/tier2_never_attempted_2026-09-22.json) joined
against results/tier2_gap_fill_registered_2026-09-22.json (the reviewed,
post-exclusion list this file mirrors).

Of the 121 vendors the scan found real matches for, 19 were excluded after
manual review 2026-09-22 -- same failure mode as tier2_batch_profiles.py's own
exclusions (a generic/company-suffix word dominating the match set, not a real
distinguishing product term), PLUS one variant _oem_name_tokens' auto-exclusion
doesn't catch: an *abbreviated* legal suffix in the device's own model_name that
doesn't literally appear in the OEM's registered name string (e.g. Carolina
Liquid Chemistries CORPORATION's devices are all prefixed "...CORP.(R)", and
"corp" != "corporation" under exact-token exclusion -- 314/333 of that vendor's
matches were this one token, none reflecting a real per-device document).
Reviewed by inspecting each flagged vendor's actual matched document title
against its device's real model_name/model_number, not just term frequency --
several short/dictionary-looking terms were kept because they are the vendor's
own real (if short) brand name and the matched document is genuinely about that
product (e.g. tyromotion's "LEXO", NanoEnTek's "ADAM", Baitella's "FISSO");
several other vendors were excluded despite a real brand-name term because the
matched document itself was generic boilerplate (Terms and Conditions, Code of
Ethics, an unrelated research paper) with no real connection to the device.

Registers into the shared PROFILES dict on import, same as every other
profiles/*.py module -- see profiles/__init__.py.
"""
from images_documents.oem_api_profile import PROFILES
from images_documents.results_paths import confirmed_matches_path
from images_documents.sitemap_crawl_profile import make_sitemap_profile

# oem_id, oem_name, domain, sitemap_url, device_count -- one row per vendor,
# sourced as described in the module docstring above.
TIER2_GAP_FILL_VENDORS = [
    {"oem_id": 8706, "oem_name": "INSTRUMENTATION LABORATORY COMPANY", "domain": "iiimedical.com", "sitemap_url": "https://iiimedical.com/sitemap.xml", "device_count": 422},
    {"oem_id": 7152, "oem_name": "OCO BIOMEDICAL INC", "domain": "ocobiomedical.com", "sitemap_url": "https://www.ocobiomedical.com/sitemap_index.xml", "device_count": 237},
    {"oem_id": 8959, "oem_name": "M.A.C. MEDICAL INC.", "domain": "macmedical.com", "sitemap_url": "https://macmedical.com/sitemap_index.xml", "device_count": 144},
    {"oem_id": 7045, "oem_name": "FUJIFILM SONOSITE, INC.", "domain": "fujifilm.com", "sitemap_url": "https://www.fujifilm.com/ae/sitemap.xml", "device_count": 131},
    {"oem_id": 5384, "oem_name": "Icad, Inc.", "domain": "www.icadmed.com", "sitemap_url": "https://www.icadmed.com/sitemap_index.xml", "device_count": 122},
    {"oem_id": 2089, "oem_name": "Gc America Inc.", "domain": "gc.dental", "sitemap_url": "https://www.gc.dental/australasia/sitemap.xml", "device_count": 116},
    {"oem_id": 10159, "oem_name": "DEPUY ORTHOPAEDICS, INC.", "domain": "www.jnjmedtech.com", "sitemap_url": "https://www.jnjmedtech.com/sitemap.xml", "device_count": 114},
    {"oem_id": 35, "oem_name": "LUMENIS BE LTD", "domain": "lumenis.com", "sitemap_url": "https://lumenis.com/sitemap_index.xml", "device_count": 109},
    {"oem_id": 2062, "oem_name": "SUNRISE MEDICAL (US) LLC", "domain": "sunrisemedical.com", "sitemap_url": "https://www.sunrisemedical.com/googlesitemap.xml", "device_count": 96},
    {"oem_id": 4927, "oem_name": "Biosense Webster Inc", "domain": "www.jnjmedtech.com", "sitemap_url": "https://www.jnjmedtech.com/sitemap.xml", "device_count": 72},
    {"oem_id": 9664, "oem_name": "DEPUY MITEK, LLC", "domain": "www.jnjmedtech.com", "sitemap_url": "https://www.jnjmedtech.com/sitemap.xml", "device_count": 67},
    {"oem_id": 11148, "oem_name": "ADLER ORTHO SPA", "domain": "adlerinstruments.com", "sitemap_url": "http://adlerinstruments.com/sitemap_index.xml", "device_count": 65},
    {"oem_id": 6393, "oem_name": "Precision Systems, Inc.", "domain": "precisionsystemsinc.com", "sitemap_url": "https://precisionsystemsinc.com/sitemap.xml", "device_count": 63},
    {"oem_id": 2188, "oem_name": "FUJIREBIO INC.", "domain": "fujirebio.com", "sitemap_url": "https://fujirebio.com/sitemap.xml", "device_count": 58},
    {"oem_id": 3154, "oem_name": "NEWCLIP TECHNICS", "domain": "newcliptechnics.com", "sitemap_url": "https://newcliptechnics.com/sitemap_index.xml", "device_count": 41},
    {"oem_id": 9663, "oem_name": "SYNTHES (U.S.A.) LP", "domain": "www.jnjmedtech.com", "sitemap_url": "https://www.jnjmedtech.com/sitemap.xml", "device_count": 40},
    {"oem_id": 11290, "oem_name": "DIESSE DIAGNOSTICA SENESE SPA", "domain": "diesse.it", "sitemap_url": "https://www.diesse.it/sitemap/", "device_count": 37},
    {"oem_id": 3806, "oem_name": "INTERSCOPE, INC", "domain": "www.interscopemed.com", "sitemap_url": "https://www.interscopemed.com/sitemap.xml", "device_count": 33},
    {"oem_id": 10927, "oem_name": "DEYMED Diagnostic s.r.o.", "domain": "deymed.com", "sitemap_url": "https://deymed.com/sitemap.xml", "device_count": 30},
    {"oem_id": 6722, "oem_name": "MEDITRINA, INC.", "domain": "avetasystem.com", "sitemap_url": "https://www.avetasystem.com/sitemap.xml", "device_count": 27},
    {"oem_id": 1617, "oem_name": "Ws Audiology Usa, Inc.", "domain": "www.wsa.com", "sitemap_url": "https://www.wsa.com/sitemap_index.xml", "device_count": 25},
    {"oem_id": 10552, "oem_name": "NanoEnTek, Inc.", "domain": "nanoentek.com", "sitemap_url": "https://www.nanoentek.com/sitemap.xml", "device_count": 25},
    {"oem_id": 7025, "oem_name": "DEVICOR MEDICAL PRODUCTS, INC.", "domain": "mammotome.com", "sitemap_url": "https://www.mammotome.com/sitemap.xml", "device_count": 23},
    {"oem_id": 7019, "oem_name": "MERGE HEALTHCARE SOLUTIONS INC.", "domain": "merative.com", "sitemap_url": "https://www.merative.com/sitemap.xml", "device_count": 23},
    {"oem_id": 9687, "oem_name": "ADVANCED STERILIZATION PRODUCTS SERVICES INC.", "domain": "asp.com", "sitemap_url": "https://asp.com/sitemap.xml", "device_count": 22},
    {"oem_id": 2423, "oem_name": "MITAKA KOHKI CO., LTD.", "domain": "www.mitakakohki.co.jp", "sitemap_url": "https://www.mitakakohki.co.jp/sitemap.xml", "device_count": 21},
    {"oem_id": 3631, "oem_name": "NEURONETICS, INC.", "domain": "neurostar.com", "sitemap_url": "https://neurostar.com/sitemap_index.xml", "device_count": 20},
    {"oem_id": 11605, "oem_name": "Viramed Biotech AG", "domain": "viramed.de", "sitemap_url": "https://viramed.de/sitemap.xml", "device_count": 20},
    {"oem_id": 5914, "oem_name": "Hi-Dow International Incorporated", "domain": "www.hidow.com", "sitemap_url": "https://www.hidow.com/sitemap_index.xml", "device_count": 18},
    {"oem_id": 10038, "oem_name": "Navinetics, Inc.", "domain": "navinetics.com", "sitemap_url": "https://navinetics.com/sitemap_index.xml", "device_count": 18},
    {"oem_id": 6823, "oem_name": "BROWNMED, INC.", "domain": "brownmed.com", "sitemap_url": "https://brownmed.com/sitemap.xml", "device_count": 17},
    {"oem_id": 8566, "oem_name": "LifeScan Europe GmbH", "domain": "lifescan.com", "sitemap_url": "https://lifescan.com/sitemap.xml", "device_count": 17},
    {"oem_id": 11243, "oem_name": "INVENTIS SRL", "domain": "inventis.it", "sitemap_url": "https://inventis.it/sitemap.xml", "device_count": 17},
    {"oem_id": 3654, "oem_name": "Fujifilm Healthcare Americas Corporation", "domain": "fujifilm.com", "sitemap_url": "https://www.fujifilm.com/ae/sitemap.xml", "device_count": 15},
    {"oem_id": 1881, "oem_name": "EMBLATION LIMITED", "domain": "emblation.com", "sitemap_url": "https://emblation.com/wp-sitemap.xml", "device_count": 14},
    {"oem_id": 8147, "oem_name": "SPORT MEDICAL TECHNOLOGY INC.", "domain": "smti.co", "sitemap_url": "https://smti.co/sitemap.xml", "device_count": 14},
    {"oem_id": 3107, "oem_name": "VISIOMED GROUP", "domain": "www.visiomed-group.com", "sitemap_url": "https://www.visiomed-group.com/wp-sitemap.xml", "device_count": 13},
    {"oem_id": 5375, "oem_name": "OPTIM LLC", "domain": "optim-llc.com", "sitemap_url": "https://optim-llc.com/sitemap_index.xml", "device_count": 13},
    {"oem_id": 1757, "oem_name": "Handi-Move", "domain": "handimove.com", "sitemap_url": "https://handimove.com/sitemap.xml", "device_count": 12},
    {"oem_id": 1685, "oem_name": "Kvikna Medical ehf.", "domain": "stratusneuro.com", "sitemap_url": "https://www.stratusneuro.com/sitemap.xml", "device_count": 11},
    {"oem_id": 9358, "oem_name": "SSCOR, INC.", "domain": "sscor.com", "sitemap_url": "https://sscor.com/sitemap.xml", "device_count": 11},
    {"oem_id": 11410, "oem_name": "Sequana Medical NV, Ghent, Zweigniederlassung Zürich", "domain": "sequanamedical.com", "sitemap_url": "https://www.sequanamedical.com/sitemap_index.xml", "device_count": 11},
    {"oem_id": 2412, "oem_name": "GALEMED CORPORATION", "domain": "galemed.com", "sitemap_url": "https://www.galemed.com/sitemap.xml", "device_count": 10},
    {"oem_id": 6981, "oem_name": "HNM STAINLESS, LLC.", "domain": "www.hnmmedical.com", "sitemap_url": "https://www.hnmmedical.com/sitemap_index.xml", "device_count": 10},
    {"oem_id": 10801, "oem_name": "DigiMed Co., Ltd.", "domain": "digimed.co.kr", "sitemap_url": "https://digimed.co.kr/sitemap.xml", "device_count": 9},
    {"oem_id": 11369, "oem_name": "Odne AG", "domain": "odne.co", "sitemap_url": "https://odne.co/sitemap_index.xml", "device_count": 9},
    {"oem_id": 2811, "oem_name": "Heidelberg Engineering GmbH", "domain": "heidelbergengineering.com", "sitemap_url": "https://heidelbergengineering.com/sitemap.xml", "device_count": 7},
    {"oem_id": 5956, "oem_name": "Catheter Precision, Inc.", "domain": "catheterprecision.com", "sitemap_url": "https://catheterprecision.com/sitemap.xml", "device_count": 7},
    {"oem_id": 10130, "oem_name": "ORTHO-CLINICAL DIAGNOSTICS, INC.", "domain": "quidelortho.com", "sitemap_url": "https://quidelortho.com/sitemap.xml", "device_count": 7},
    {"oem_id": 10304, "oem_name": "MEDMONT INTERNATIONAL PTY LTD", "domain": "medmont.com.au", "sitemap_url": "https://medmont.com.au/sitemap.xml", "device_count": 7},
    {"oem_id": 11278, "oem_name": "ACEM SPA", "domain": "www.acem.it", "sitemap_url": "https://www.acem.it/sitemap_index.xml", "device_count": 7},
    {"oem_id": 1956, "oem_name": "REMOTE DIAGNOSTIC TECHNOLOGIES LIMITED", "domain": "www.abhi.org.uk", "sitemap_url": "https://www.abhi.org.uk/sitemap", "device_count": 6},
    {"oem_id": 2736, "oem_name": "Oehm und Rehbein GmbH", "domain": "or-technology.com", "sitemap_url": "https://or-technology.com/sitemap_index.xml", "device_count": 6},
    {"oem_id": 5696, "oem_name": "EMPATICA SRL", "domain": "empatica.com", "sitemap_url": "https://www.empatica.com/sitemap.xml", "device_count": 6},
    {"oem_id": 7949, "oem_name": "MEDICAL GRAPHICS CORPORATION", "domain": "mgcdiagnostics.com", "sitemap_url": "https://mgcdiagnostics.com/sitemap.xml", "device_count": 6},
    {"oem_id": 9365, "oem_name": "Diacor, Inc.", "domain": "diacorinc.com", "sitemap_url": "https://diacorinc.com/wp-sitemap.xml", "device_count": 6},
    {"oem_id": 9783, "oem_name": "Fujirebio Diagnostics AB", "domain": "fujirebio.com", "sitemap_url": "https://fujirebio.com/sitemap.xml", "device_count": 6},
    {"oem_id": 11400, "oem_name": "HOCOMA AG", "domain": "www.hocoma.com", "sitemap_url": "https://www.hocoma.com/us/sitemap_index.xml", "device_count": 6},
    {"oem_id": 1261, "oem_name": "Jiangmen Dacheng Medical Equipment Co., Ltd.", "domain": "gentherm.com", "sitemap_url": "https://gentherm.com/sitemap.xml", "device_count": 5},
    {"oem_id": 1774, "oem_name": "NEURENT MEDICAL LIMITED", "domain": "neuromark.com", "sitemap_url": "https://neuromark.com/sitemap.xml", "device_count": 5},
    {"oem_id": 1687, "oem_name": "SWORD HEALTH, S.A.", "domain": "swordhealth.com", "sitemap_url": "https://sword.com/sitemap.xml", "device_count": 5},
    {"oem_id": 2426, "oem_name": "PREXION CORPORATION", "domain": "prexion.com", "sitemap_url": "https://www.prexion.com/sitemap_index.xml", "device_count": 5},
    {"oem_id": 4956, "oem_name": "Seneca Devices, Inc.", "domain": "senecadevices.com", "sitemap_url": "https://senecadevices.com/sitemap_index.xml", "device_count": 5},
    {"oem_id": 6419, "oem_name": "Blickman Industries, LLC", "domain": "blickman.com", "sitemap_url": "https://www.blickman.com/sitemap.xml", "device_count": 5},
    {"oem_id": 9740, "oem_name": "The Surgical Company International B.V.", "domain": "tsc-life.com", "sitemap_url": "https://www.tsc-life.com/sitemap_index.xml", "device_count": 5},
    {"oem_id": 912, "oem_name": "Wingderm Electro-Optics Ltd.", "domain": "www.wingderm.com", "sitemap_url": "https://www.wingderm.com/sitemap_index.xml", "device_count": 4},
    {"oem_id": 1679, "oem_name": "Norlase ApS", "domain": "norlase.com", "sitemap_url": "https://norlase.com/sitemap_index.xml", "device_count": 4},
    {"oem_id": 2666, "oem_name": "MAICO Diagnostics GmbH", "domain": "maico-diagnostics.com", "sitemap_url": "https://maico-diagnostics.com/sitemap.xml", "device_count": 4},
    {"oem_id": 4365, "oem_name": "Balance Ophthalmics Inc.", "domain": "balanceophthalmics.com", "sitemap_url": "https://www.balanceophthalmics.com/sitemap.xml", "device_count": 4},
    {"oem_id": 4756, "oem_name": "MediBeacon Inc.", "domain": "medibeacon.com", "sitemap_url": "https://www.medibeacon.com/sitemap_index.xml", "device_count": 4},
    {"oem_id": 5991, "oem_name": "SOTA PRECISION OPTICS, INC.", "domain": "www.sotaimaging.com", "sitemap_url": "https://www.sotaimaging.com/sitemap.xml", "device_count": 4},
    {"oem_id": 8565, "oem_name": "LifeScan U.S. LLC", "domain": "lifescan.com", "sitemap_url": "https://lifescan.com/sitemap.xml", "device_count": 4},
    {"oem_id": 1065, "oem_name": "Shenzhen Vivolight Medical Device & Technology Co., Ltd.", "domain": "vivolight.com", "sitemap_url": "https://www.vivolight.com/sitemap.xml", "device_count": 3},
    {"oem_id": 1544, "oem_name": "Athlos Oy", "domain": "athlos.fi", "sitemap_url": "https://athlos.fi/sitemap.xml", "device_count": 3},
    {"oem_id": 3573, "oem_name": "Verathon Medical (Canada) ULC", "domain": "verathon.com", "sitemap_url": "https://verathon.com/sitemap.xml", "device_count": 3},
    {"oem_id": 3980, "oem_name": "TIME MEDICAL SYSTEMS", "domain": "time-medical.com", "sitemap_url": "https://www.time-medical.com/sitemap.xml", "device_count": 3},
    {"oem_id": 5529, "oem_name": "ScottCare Cardiovascular Solutions", "domain": "scottcare.com", "sitemap_url": "https://scottcaredev.wpenginepowered.com/sitemap_index.xml", "device_count": 3},
    {"oem_id": 5949, "oem_name": "THERMASOLUTIONS, INC.", "domain": "thermasolutions.com", "sitemap_url": "https://www.thermasolutions.com/sitemap_index.xml", "device_count": 3},
    {"oem_id": 6598, "oem_name": "United Therapeutics Corporation", "domain": "unither.com", "sitemap_url": "https://www.unither.com/sitemap.xml", "device_count": 3},
    {"oem_id": 9562, "oem_name": "RGK WHEELCHAIRS LIMITED", "domain": "rgkwheelchairs.com", "sitemap_url": "https://rgkwheelchairs.com/sitemap.xml", "device_count": 3},
    {"oem_id": 1123, "oem_name": "CareRay Digital Medical Technology Co., Ltd.", "domain": "careray.com", "sitemap_url": "https://careray.com/wp-sitemap.xml", "device_count": 2},
    {"oem_id": 3179, "oem_name": "MAK-SYSTEM GROUP LIMITED", "domain": "mak-system.com", "sitemap_url": "https://mak-system.com/sitemap_index.xml", "device_count": 2},
    {"oem_id": 3574, "oem_name": "VERATHON INC", "domain": "verathon.com", "sitemap_url": "https://verathon.com/sitemap.xml", "device_count": 2},
    {"oem_id": 4585, "oem_name": "DGNCT LLC", "domain": "diagnocat.com", "sitemap_url": "https://diagnocat.com/sitemap.xml", "device_count": 2},
    {"oem_id": 9004, "oem_name": "Christie Medical Holdings, Inc.", "domain": "christiemed.com", "sitemap_url": "https://christiemed.com/sitemap.xml", "device_count": 2},
    {"oem_id": 11504, "oem_name": "MY01 Inc", "domain": "my01.io", "sitemap_url": "https://my01.io/sitemap.xml", "device_count": 2},
    {"oem_id": 1825, "oem_name": "KOKO PFT LTD", "domain": "www.kokopft.com", "sitemap_url": "https://www.kokopft.com/sitemap_index.xml", "device_count": 1},
    {"oem_id": 1575, "oem_name": "LABTECH Kereskedelmi és Mérnöki Szolgáltató Korlátolt Felel&#337;sség&#369; Társaság", "domain": "www.labtech.hu", "sitemap_url": "https://www.labtech.hu/sitemap_index.xml", "device_count": 1},
    {"oem_id": 1865, "oem_name": "ADVANCED VEHICLE CONCEPTS LIMITED", "domain": "www.quingo.com", "sitemap_url": "https://www.quingo.com/sitemap.xml", "device_count": 1},
    {"oem_id": 2571, "oem_name": "ONCARE GmbH", "domain": "myoncare.com", "sitemap_url": "https://www.myoncare.com/sitemap.xml", "device_count": 1},
    {"oem_id": 2942, "oem_name": "A. Schweickhardt GmbH & Co. KG", "domain": "schwert.com", "sitemap_url": "https://www.schwert.com/wp-sitemap.xml", "device_count": 1},
    {"oem_id": 2570, "oem_name": "BTT Health GmbH", "domain": "btt-health.com", "sitemap_url": "https://btt-health.com/wp-sitemap.xml", "device_count": 1},
    {"oem_id": 4102, "oem_name": "DRW MEDICAL LLC", "domain": "www.drwmedical.com", "sitemap_url": "https://www.drwmedical.com/sitemap.xml", "device_count": 1},
    {"oem_id": 5780, "oem_name": "TERATECH CORPORATION", "domain": "terason.com", "sitemap_url": "https://www.terason.com/sitemap_index.xml", "device_count": 1},
    {"oem_id": 8377, "oem_name": "Focal Healthcare Inc", "domain": "focalhealthcare.com", "sitemap_url": "https://focalhealthcare.com/wp-sitemap.xml", "device_count": 1},
    {"oem_id": 9165, "oem_name": "EPSILON IMAGING", "domain": "epsilon-imaging.com", "sitemap_url": "https://epsilon-imaging.com/sitemap_index.xml", "device_count": 1},
    {"oem_id": 9452, "oem_name": "ELECTROMED, INC.", "domain": "smartvest.com", "sitemap_url": "https://www.smartvest.com/sitemap_index.xml", "device_count": 1},
    {"oem_id": 10131, "oem_name": "ORTHO CLINICAL DIAGNOSTICS", "domain": "quidelortho.com", "sitemap_url": "https://quidelortho.com/sitemap.xml", "device_count": 1},
    {"oem_id": 10942, "oem_name": "MENTICE SPAIN S.L.", "domain": "mentice.com", "sitemap_url": "https://www.mentice.com/sitemap.xml", "device_count": 1},
    {"oem_id": 11150, "oem_name": "MEDENCY SRL", "domain": "medency.com", "sitemap_url": "https://www.medency.com/index.php?option=com_jmap&view=sitemap&format=xml&lang=en", "device_count": 1},
    {"oem_id": 11281, "oem_name": "NEURON GUARD SRL", "domain": "neuronguard.com", "sitemap_url": "https://neuronguard.com/wp-sitemap.xml", "device_count": 1},
    {"oem_id": 11427, "oem_name": "Baitella AG", "domain": "fisso.com", "sitemap_url": "https://fisso.com/sitemap.xml", "device_count": 1},
]

for _v in TIER2_GAP_FILL_VENDORS:
    _base_url = _v["domain"] if "://" in _v["domain"] else f'https://{_v["domain"]}'
    _name = f'tier2_gap_{_v["oem_id"]}'
    PROFILES[_name] = make_sitemap_profile(
        name=_name,
        oem_ids=[_v["oem_id"]],
        base_url=_base_url,
        sitemap_url=_v["sitemap_url"],
        out_path=confirmed_matches_path(_name),
        s3_prefix=f'tier2-gap-{_v["oem_id"]}',
        oem_name=_v["oem_name"],
    )
