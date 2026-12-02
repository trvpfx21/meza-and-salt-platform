# 08 — Branch Location Verification (seed data input)

**Date:** 2 November 2026 · Requirement from brief: "Verify all locations and coordinates before using them."
Operator's own site confirms the three branches: [mezaandsalt.com](https://mezaandsalt.com/) — *Kisimenti, Opp. Acacia Mall* · *KTL Mall, Kyanja* · *Palm Village Mall, Opp KIU, Kansanga*.

**None of the three buildings is mapped in OpenStreetMap**, and Nominatim returns no match for "Meza and Salt", "Palm Village Mall" or "KTL Mall". All coordinates below are therefore **APPROXIMATE, anchored on verified OSM features**, and must be field-confirmed (pin drop by staff) before launch.

## Seed table

| Branch (spec name) | Approx. lat | Approx. lon | Confidence | Anchor & sources | Field task |
|---|---|---|---|---|---|
| **Kisementi — Cooper Road, opposite Acacia Mall** | **0.3376** | **32.5875** | Medium-high (±100 m) | Acacia Mall OSM way 390382851 = 0.3365912, 32.5877299; Cooper Road OSM way 45343658 runs ~110 m NNW of the mall; listing "right across from Acacia Mall": [Wanderlog](https://wanderlog.com/place/details/3000991/meza--salt--kisementi) | Confirm shopfront pin opposite the mall (do **not** seed Cooper Rd midpoint 0.3383/32.5873 — that overshoots ~180 m north) |
| **KTL Mall — Kyanja** | **0.3920** | **32.6015** | **Low (area only, ±250 m)** | Kyanja trading centre: OSM node 1152720977 (0.3951672, 32.5948028 = neighbourhood centroid, **not** the mall); Kyanja Road "KYANJA" node 0.3918138, 32.6021384. **"KTL Mall" name unverified** — several other malls exist in Kyanja (Kyanja Mall, US Mall, West Mall…). "Ggaba Road" in some notes is wrong: Kyanja is Nakawa division, NE Kampala | **On-site verification of mall name + entrance coordinates required before launch** |
| **Palm Village Mall — Kansanga, opposite KIU** | **0.2942** | **32.6051** | Medium (±150 m) | KIU gate OSM node 4104858692 = 0.2941955, 32.6051148; KIU way 798389346 = 0.2946397, 32.6049284; retailers use "Palm Village Mall, (opp KIU gate, Kansanga)". Caution: a *different* "Palm Village Mall" exists in Naguru (name collision); IUEA at 0.2859/32.6078 is **not** KIU | Confirm pin on Ggaba Rd opposite KIU gate |

**Sources:** [mezaandsalt.com](https://mezaandsalt.com/) · OpenStreetMap/Nominatim (way/node IDs above) · [Wanderlog listing](https://wanderlog.com/place/details/3000991/meza--salt--kisementi) · [Kyanja Mall letting page (different mall)](https://spectrumproperties.co.ug/property/kyanja-mall-to-let/)
**Fetch limitations:** Overpass API returned 406/timeout; Daily Monitor/TripAdvisor 403 — those texts were not verified.

## How this becomes seed data
- `branches.latitude/longitude` set to the table values; `coordinate_source = 'approximate_osm_anchor'` (value stored, shown in owner dashboard until field-verified → then `'field_verified'`).
- Delivery zones/radius and nearest-branch selection **use these coordinates from day one**, but the owner dashboard displays the verification status so nobody mistakes an anchor for a surveyed point.
- After field confirmation, one Alembic data migration updates the three rows (no code change).
