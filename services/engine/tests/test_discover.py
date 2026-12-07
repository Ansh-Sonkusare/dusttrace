import numpy as np
import pytest
from rasterio.transform import from_origin

from dusttrace import discover

# A 100 x 100 px (1 km) patch of UTM 43N around Andheri East, 10 m pixels.
TRANSFORM = from_origin(276000, 2117000, 10, 10)
CRS = "EPSG:32643"


def scene(bare=None, cloud=None):
    """Vegetated scene; `bare` (rows, cols) slices become bare soil; `cloud` slices are flagged cloudy."""
    shape = (100, 100)
    b = {"blue": np.full(shape, 400.0), "red": np.full(shape, 300.0), "nir": np.full(shape, 3000.0),
         "swir16": np.full(shape, 1500.0), "scl": np.full(shape, 4)}  # SCL 4 = vegetation
    if bare is not None:
        for k, v in {"blue": 1200.0, "red": 1600.0, "nir": 2000.0, "swir16": 3200.0}.items():
            b[k][bare] = v
        b["scl"][bare] = 5  # bare soil
    if cloud is not None:
        b["scl"][cloud] = 9  # cloud, high probability
    return b


def test_bare_soil_index_rises_and_ndvi_falls_on_cleared_ground():
    veg, bare = discover.indices(scene()), discover.indices(scene(bare=(slice(0, 100), slice(0, 100))))
    assert bare["bsi"].mean() > veg["bsi"].mean() + 0.2
    assert bare["ndvi"].mean() < veg["ndvi"].mean() - 0.3


def test_change_mask_finds_new_clearing_and_ignores_clouds():
    before = scene()
    after = scene(bare=(slice(20, 30), slice(40, 55)), cloud=(slice(60, 80), slice(0, 100)))
    after["blue"][60:80, :] = 5000.0  # a bright cloud would look like change if not masked
    m = discover.change_mask(before, after)
    assert m[20:30, 40:55].all()
    assert not m[60:80, :].any()
    assert m.sum() == 10 * 15


def test_candidates_are_patches_big_enough_with_positions_and_areas():
    m = np.zeros((100, 100), dtype=bool)
    m[20:30, 40:55] = True   # 150 px = 15,000 m2
    m[90:92, 5:7] = True     # 4 px = 400 m2: too small
    cands = discover.candidates(m, TRANSFORM, CRS)
    assert len(cands) == 1
    c = cands[0]
    assert c["area_m2"] == 15000
    assert 19.0 < c["lat"] < 19.2 and 72.7 < c["lon"] < 73.0


def test_matching_candidates_to_known_sites():
    cands = [{"lat": 19.1170, "lon": 72.8560, "area_m2": 9000}, {"lat": 19.1300, "lon": 72.8900, "area_m2": 4000}]
    sites = [{"id": "A", "lat": 19.1172, "lon": 72.8563}, {"id": "Z", "lat": 19.1000, "lon": 72.8400}]
    matched = discover.match(cands, sites, radius_m=300)
    assert [c["site_id"] for c in matched] == ["A", None]


def _at(lat, lon, **kw):
    return {"lat": lat, "lon": lon, **kw}


def test_scored_against_mapped_areas_and_officer_verdicts_with_unchecked_candidates_counted_wrong():
    osm = [_at(19.1100, 72.8600, id="osm-1"), _at(19.1200, 72.8700, id="osm-2"), _at(19.1300, 72.8800, id="osm-3"),
           _at(19.1000, 72.8500, id="osm-4")]
    confirmed = [_at(19.1250, 72.8950, id="sat-9")]   # a site an officer confirmed
    rejected = [_at(19.1050, 72.8900)]                 # a candidate an officer rejected
    cands = [_at(19.1101, 72.8602), _at(19.1102, 72.8598),  # both on osm-1
             _at(19.1199, 72.8702),                         # osm-2
             _at(19.1251, 72.8951),                         # the confirmed site
             _at(19.1052, 72.8901),                         # where the rejected one was (about 30 m off)
             _at(19.1400, 72.8400), _at(19.0950, 72.8800)]  # nobody has looked
    s = discover.evaluate(cands, osm, confirmed, rejected)
    assert s == pytest.approx({"candidates": 7, "near_osm": 3, "near_confirmed": 1, "rejected": 1, "unchecked": 2,
                               "osm_sites": 4, "osm_found": 2, "precision": 4 / 7, "recall": 2 / 4})


def test_a_rejection_only_covers_the_patch_it_was_about_and_a_real_site_wins():
    s = discover.evaluate([_at(19.1100, 72.8600), _at(19.1050, 72.8900)], [_at(19.1101, 72.8601, id="osm-1")], [],
                          [_at(19.1100, 72.8600), _at(19.1060, 72.8900)])  # 111 m from the second candidate
    assert (s["near_osm"], s["rejected"], s["unchecked"]) == (1, 0, 1)


def test_no_candidates_or_no_mapped_areas_give_no_score_rather_than_zero():
    assert discover.evaluate([], [_at(19.11, 72.86, id="osm-1")], [], [])["precision"] is None
    assert discover.evaluate([_at(19.11, 72.86)], [], [], [])["recall"] is None
