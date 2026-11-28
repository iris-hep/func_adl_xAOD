import pytest

from tests.atlas.xaod.utils import atlas_xaod_dataset
from tests.utils.general import get_lines_of_code
from tests.utils.locators import find_line_with, find_open_blocks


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
