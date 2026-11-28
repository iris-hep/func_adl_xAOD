import pytest

import func_adl_xAOD.common.cpp_types as ctyp
from tests.atlas.xaod.utils import atlas_xaod_dataset
from tests.utils.general import get_lines_of_code
from tests.utils.locators import find_line_numbers_with, find_line_with, find_open_blocks


@pytest.fixture
def jet_tracks():
    ctyp.add_method_type_info(
        "xAOD::Jet",
        "JetTracks",
        ctyp.collection(
            ctyp.terminal("xAOD::Track", p_depth=1),
            "std::vector<xAOD::Track>",
            p_depth=1,
        ),
    )


@pytest.fixture
def filtered_jets(jet_tracks):
    return atlas_xaod_dataset(qastle_roundtrip=True).Select(
        "lambda e: e.Jets('AntiKt4EMTopoJets').Where(lambda j: j.pt() > 30000)"
    )


@pytest.mark.parametrize("filter_tracks", ["", ".Where(lambda t: t.pt() > 500)"])
def test_nested_projections_share_inner_loop(filtered_jets, filter_tracks):
    query = filtered_jets.Select(
        f"lambda jets: jets.Select(lambda j: j.JetTracks('fork'){filter_tracks})"
    ).Select(
        """lambda tracks: {
            'pt': tracks.Select(lambda ts: ts.Select(lambda t: t.pt())),
            'eta': tracks.Select(lambda ts: ts.Select(lambda t: t.eta())),
        }"""
    )
    lines = get_lines_of_code(query.value())
    outer, inner = find_line_numbers_with("for (auto &&", lines)
    assert "JetTracks(" in lines[inner]
    track_filter = find_line_numbers_with(">500", lines)
    assert len(track_filter) == bool(filter_tracks)

    # Each jet gets its own pair of vectors, including when no track passes.
    # Both scalars append inside the shared loop in the order of its input.
    for column, accessor in (("pt", "->pt()"), ("eta", "->eta()")):
        fill = find_line_with(f"_{column}", lines)
        vector = lines[fill].split(".push_back(")[1].split(")")[0]
        declaration = find_line_with(f" {vector};", lines)
        append = find_line_with(f"{vector}.push_back(", lines)
        assert accessor in lines[append]
        assert find_open_blocks(lines[:declaration]) == find_open_blocks(lines[:fill])
        assert lines[outer] in find_open_blocks(lines[:fill])
        assert lines[inner] not in find_open_blocks(lines[:fill])
        assert lines[inner] in find_open_blocks(lines[:append])
        if track_filter:
            assert lines[track_filter[0]] in find_open_blocks(lines[:append])


def test_nested_projections_keep_independent_collections(filtered_jets):
    query = filtered_jets.Select("""lambda jets: {
            'pt': jets.Select(lambda j: j.JetTracks('fork').Select(lambda t: t.pt())),
            'eta': jets.Select(lambda j: j.JetTracks('fork').Select(lambda t: t.eta())),
        }""")
    lines = get_lines_of_code(query.value())
    assert len(find_line_numbers_with("->JetTracks(", lines)) == 2


def test_nested_projections_of_repeated_event_lookup_use_shared_outer_scope(jet_tracks):
    query = atlas_xaod_dataset(qastle_roundtrip=True).Select("""lambda e: {
        'jet_pt': [j.pt() for j in e.Jets('AntiKt4EMTopoJets')],
        'track_pt': [[t.pt() for t in j.JetTracks('fork') if t.pt() > 500]
                     for j in e.Jets('AntiKt4EMTopoJets')],
        'track_eta': [[t.eta() for t in j.JetTracks('fork') if t.pt() > 500]
                      for j in e.Jets('AntiKt4EMTopoJets')],
    }""")
    lines = get_lines_of_code(query.value())
    outer, inner_pt, inner_eta = find_line_numbers_with("for (auto &&", lines)
    assert "->JetTracks(" in lines[inner_pt]
    assert "->JetTracks(" in lines[inner_eta]
    assert len(find_line_numbers_with("evtStore()->retrieve(", lines)) == 1
    for column, inner in (("track_pt", inner_pt), ("track_eta", inner_eta)):
        output = find_line_with(f"_{column}", lines)
        vector = lines[output].split(".push_back(")[1].split(")")[0]
        declaration = find_line_with(f" {vector};", lines)
        append = find_line_with(f"{vector}.push_back(", lines)
        assert find_open_blocks(lines[:declaration]) == find_open_blocks(lines[:output])
        assert lines[outer] in find_open_blocks(lines[:declaration])
        assert lines[inner] in find_open_blocks(lines[:append])


@pytest.mark.parametrize("filter_tracks", ["", ".Where(lambda t: track_pt(t) > 500)"])
def test_nested_projections_share_inner_loop_with_injected_cpp(filtered_jets, filter_tracks):
    query = (
        filtered_jets.MetaData(
            {
                "metadata_type": "add_cpp_function",
                "name": "track_pt",
                "code": ["double result = track->pt()"],
                "result": "result",
                "include_files": [],
                "arguments": ["track"],
                "return_type": "double",
            }
        )
        .Select(f"lambda jets: jets.Select(lambda j: j.JetTracks('fork'){filter_tracks})")
        .Select("""lambda tracks: {
                'pt': tracks.Select(lambda ts: ts.Select(lambda t: track_pt(t))),
                'eta': tracks.Select(lambda ts: ts.Select(lambda t: t.eta())),
            }""")
    )
    lines = get_lines_of_code(query.value())
    outer, inner = find_line_numbers_with("for (auto &&", lines)
    assert "->JetTracks(" in lines[inner]
    for column in ("pt", "eta"):
        append = next(i for i, line in enumerate(lines) if line.lstrip().startswith(f"_{column}"))
        vector = lines[append].split(".push_back(")[1].split(")")[0]
        fill = find_line_with(f"{vector}.push_back(", lines)
        assert lines[inner] in find_open_blocks(lines[:fill])
        assert lines[outer] in find_open_blocks(lines[:append])
        assert lines[inner] not in find_open_blocks(lines[:append])
    helper = find_line_with("double result = ", lines)
    assert lines[inner] in find_open_blocks(lines[:helper])
    assert len(find_line_numbers_with(">500", lines)) == bool(filter_tracks)


@pytest.mark.parametrize("qastle_roundtrip", [False, True])
@pytest.mark.parametrize(
    "projection",
    [
        """{
            'pt': jets.Select(lambda j: j.pt()),
            'eta': jets.Select(lambda j: j.eta()),
            'phi': jets.Select(lambda j: j.phi()),
        }""",
        """(
            jets.Select(lambda j: j.pt()),
            jets.Select(lambda j: j.eta()),
            jets.Select(lambda j: j.phi()),
        )""",
    ],
)
def test_shared_filtered_jet_projections_use_one_loop(projection, qastle_roundtrip):
    result = (
        atlas_xaod_dataset(qastle_roundtrip=qastle_roundtrip)
        .Select(
            "lambda e: e.Jets('AntiKt4EMTopoJets')"
            ".Where(lambda j: j.pt() > 30000 and abs(j.eta()) < 2.4)"
        )
        .Select(f"lambda jets: {projection}")
        .value()
    )
    lines = get_lines_of_code(result)
    code = "\n".join(lines)
    assert code.count("for (auto &&") == 1
    assert code.count(">30000") == 1
    assert code.count("<2.4") == 1
    loop = lines[find_line_with("for (auto &&", lines)]
    for accessor in ("pt()", "eta()", "phi()"):
        index = next(i for i, line in enumerate(lines) if "push_back" in line and accessor in line)
        blocks = find_open_blocks(lines[:index])
        assert blocks[-2] == loop
        assert blocks[-1].strip().startswith("if (bool_op")
    assert loop not in find_open_blocks(lines[: find_line_with("->Fill()", lines)])


def test_projections_keep_distinct_filters():
    result = (
        atlas_xaod_dataset()
        .Select("lambda e: e.Jets('AntiKt4EMTopoJets')")
        .Select("""lambda jets: {
                'pt': jets.Where(lambda j: j.pt() > 30000).Select(lambda j: j.pt()),
                'eta': jets.Where(lambda j: abs(j.eta()) < 2.4).Select(lambda j: j.eta()),
            }""")
        .value()
    )
    lines = get_lines_of_code(result)
    for name, cut in (("_pt", ">30000"), ("_eta", "<2.4")):
        index = find_line_with(name, lines)
        assert ".push_back(" in lines[index]
        assert cut in find_open_blocks(lines[:index])[-1]


@pytest.mark.parametrize("qastle_roundtrip", [False, True])
def test_shared_unfiltered_muon_segments_use_one_loop(qastle_roundtrip):
    result = (
        atlas_xaod_dataset(qastle_roundtrip=qastle_roundtrip)
        .MetaData(
            {
                "metadata_type": "add_atlas_event_collection_info",
                "name": "MuonSegments",
                "include_files": ["xAODMuon/MuonSegmentContainer.h"],
                "container_type": "xAOD::MuonSegmentContainer",
                "element_type": "xAOD::MuonSegment",
                "contains_collection": True,
            }
        )
        .Select("lambda e: e.MuonSegments('MuonSegments')")
        .Select("""lambda segments: {
            'x': [s.x() for s in segments],
            'y': [s.y() for s in segments],
            'z': [s.z() for s in segments],
        }""")
        .value()
    )
    lines = get_lines_of_code(result)
    loop = lines[find_line_with("for (auto &&", lines)]
    assert sum("for (auto &&" in line for line in lines) == 1
    pushes = [i for i, line in enumerate(lines) if ".push_back(" in line]
    assert len(pushes) == 3
    for index, field in zip(pushes, ("x", "y", "z")):
        assert f"->{field}()" in lines[index]
        assert find_open_blocks(lines[:index])[-1] == loop
    assert loop not in find_open_blocks(lines[: find_line_with("->Fill()", lines)])


@pytest.mark.parametrize(
    ("eta_source", "expected_loops"),
    [
        ("e.Jets('AntiKt4EMTopoJets')", 1),
        ("e.Jets('AntiKt4EMPFlowJets')", 2),
        ("e.Muons('AntiKt4EMTopoJets')", 2),
    ],
)
def test_unfiltered_collection_calls_share_only_the_same_store_collection(
    eta_source, expected_loops
):
    result = atlas_xaod_dataset().Select(f"""lambda e: {{
            'pt': [j.pt() for j in e.Jets('AntiKt4EMTopoJets')],
            'eta': [j.eta() for j in {eta_source}],
        }}""").value()
    lines = get_lines_of_code(result)
    loops = [line for line in lines if "for (auto &&" in line]
    assert len(loops) == expected_loops
    assert sum("evtStore()->retrieve(" in line for line in lines) == expected_loops
    for column, loop in zip(("_pt", "_eta"), (loops[0], loops[-1])):
        assert loop in find_open_blocks(lines[: find_line_with(column, lines)])


def test_unfiltered_projections_share_loop_with_injected_cpp():
    result = (
        atlas_xaod_dataset()
        .MetaData(
            {
                "metadata_type": "add_cpp_function",
                "name": "custom_projection",
                "include_files": [],
                "arguments": ["jet"],
                "code": ["double result = jet->pt()"],
                "result": "result",
                "return_type": "double",
            }
        )
        .Select("lambda e: e.Jets('AntiKt4EMTopoJets')")
        .Select("""lambda jets: {
            'pt': [custom_projection(j) for j in jets],
            'eta': [j.eta() for j in jets],
        }""")
        .value()
    )
    lines = get_lines_of_code(result)
    (loop,) = [line for line in lines if "for (auto &&" in line]
    for code in ("double result = ", "_pt", "_eta"):
        index = next(i for i, line in enumerate(lines) if line.lstrip().startswith(code))
        assert loop in find_open_blocks(lines[:index])
