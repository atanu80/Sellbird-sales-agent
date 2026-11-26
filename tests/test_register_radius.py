"""Radius search in discovery's register providers.

Records placed from their postcodes are found around a town, nearest first;
records with no position still turn up by name; a nation is the whole
register. Every record here is fictional.
"""

from sellbird.collectors import contracts as C
from sellbird.collectors import discover as D
from sellbird.collectors.cqc import Location

TOWN = "52.0000,-1.0000,25"       # a fictional town centre, 25 km


def loc(id, city, lat=None, lng=None, services=("supported housing",)):
    return Location(id=id, name=f"Example {id}", city=city, lat=lat, lng=lng,
                    services=list(services))


def records():
    return [
        loc("far", "Farton", 53.0, -1.0),           # ~111 km away
        loc("near2", "Otherby", 52.15, -1.0),        # ~17 km
        loc("near1", "Newtown", 52.01, -1.0),        # ~1 km
        loc("noplace", "Newtown"),                   # no position, right town
        loc("noplace-elsewhere", "Farton"),          # no position, wrong town
    ]


def ids(found):
    return [r.id for r in found]


def test_radius_finds_placed_records_nearest_first_then_unplaced_by_name():
    found = D.register_near(records(), "Newtown", TOWN)
    assert ids(found) == ["near1", "near2", "noplace"]


def test_a_nation_is_the_whole_register_even_with_a_coordinate():
    found = D.register_near(records(), "England", TOWN)
    assert ids(found) == ids(records())


def test_no_or_bad_coordinate_falls_back_to_the_place_name():
    assert ids(D.register_near(records(), "Newtown", "")) == ["near1", "noplace"]
    assert ids(D.register_near(records(), "Newtown", "x,y")) == ["near1", "noplace"]


def test_a_missing_radius_means_25_km():
    assert D.register_radius("Newtown", "52,-1") == (52.0, -1.0, 25.0)
    assert D.register_radius("Scotland", "56,-4,40") is None


def supplier(id, city, lat=None, lng=None):
    return C.ContractSupplier(id=id, name=f"Example {id}", city=city, lat=lat, lng=lng,
                              services=["floating support"], contract_kind="floating support",
                              contract_buyer="Example Borough Council")


def test_a_reader_with_its_own_search_keeps_its_unplaced_name_matches():
    sups = [supplier("cf-far", "Farton", 53.0, -1.0),
            supplier("cf-near", "Newtown", 52.01, -1.0),
            supplier("cf-noplace", "Newtown")]
    found = D.module_near(C.search, sups, "floating support", "Newtown", TOWN)
    assert ids(found) == ["cf-near", "cf-noplace"]
    # Without a coordinate the reader's own place-name search is used as is.
    assert ids(D.module_near(C.search, sups, "floating support", "Newtown", "")) == \
        ["cf-near", "cf-noplace"]


def test_contracts_provider_searches_by_radius_and_by_nation():
    sups = [supplier("cf-far", "Farton", 53.0, -1.0),
            supplier("cf-near", "Newtown", 52.01, -1.0)]
    provider = D.ContractsRegister()
    near = provider._search(sups, D.DiscoveryQuery(
        term="floating support service", location="Newtown", coordinate=TOWN))
    assert ids(near) == ["cf-near"]
    whole = provider._search(sups, D.DiscoveryQuery(
        term="floating support service", location="England", coordinate=TOWN))
    assert sorted(ids(whole)) == ["cf-far", "cf-near"]


def test_only_registers_with_positions_ask_for_coordinates():
    assert D.SocialHousingRegister.needs_coordinates
    assert D.CharitiesRegister.needs_coordinates
    assert D.ContractsRegister.needs_coordinates
    assert not D.CareInspectorateRegister.needs_coordinates
    assert not D.CiwRegister.needs_coordinates
    assert not D.RqiaRegister.needs_coordinates
