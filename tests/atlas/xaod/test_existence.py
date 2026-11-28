import pytest

import func_adl_xAOD.common.cpp_types as ctyp
from tests.atlas.xaod.utils import atlas_xaod_dataset
from tests.utils.general import get_lines_of_code
from tests.utils.locators import find_line_with, find_open_blocks


@pytest.mark.parametrize(
    "check",
    [
        "len(e.Jets('jets').Where(lambda j: j.pt() > 30000)) > 0",
        "e.Jets('jets').Where(lambda j: j.pt() > 30000).Count() > 0",
    ],
)
def test_existence_check_stops_on_first_match(check):
    result = atlas_xaod_dataset().Where(f"lambda e: {check}").Select("lambda e: 1").value()
    lines = get_lines_of_code(result)
    index = find_line_with("break;", lines)
    blocks = find_open_blocks(lines[:index])
    assert blocks[-2].strip().startswith("for (auto &&")
    assert ">30000" in blocks[-1]
    assert " = true;" in lines[index - 1]
    found = lines[index - 1].split(" = ")[0].strip()
    assert any(line.strip() == f"bool {found} (false);" for line in lines[:index])
    assert blocks[-2] not in find_open_blocks(lines[: find_line_with("->Fill()", lines)])
    assert all("aggResult" not in line for line in lines)


def test_primary_vertex_existence_with_a_bound_collection():
    ctyp.define_enum("xAOD.VxType", "VertexType", ["PriVtx"])
    ctyp.add_method_type_info(
        "xAOD::Vertex", "vertexType", ctyp.terminal("xAOD::VxType::VertexType")
    )
    result = (
        atlas_xaod_dataset()
        .MetaData(
            {
                "metadata_type": "add_atlas_event_collection_info",
                "name": "Vertices",
                "include_files": ["xAODTracking/VertexContainer.h"],
                "container_type": "xAOD::VertexContainer",
                "element_type": "xAOD::Vertex",
                "contains_collection": True,
            }
        )
        .Select(
            "lambda e: {'vertices': e.Vertices('PrimaryVertices')"
            ".Where(lambda v: v.vertexType() == xAOD.VxType.VertexType.PriVtx)}"
        )
        .Where("lambda row: len(row['vertices']) > 0")
        .Select("lambda row: 1")
        .value()
    )
    lines = get_lines_of_code(result)
    index = find_line_with("break;", lines)
    assert "->vertexType()==xAOD::VxType::PriVtx" in find_open_blocks(lines[:index])[-1]


@pytest.mark.parametrize("existence_first", [True, False])
def test_existence_does_not_shorten_other_consumers(existence_first):
    check = "'present': jets.Count() > 0"
    columns = "'pt': jets.Select(lambda j: j.pt()), 'count': jets.Count()"
    fields = f"{check}, {columns}" if existence_first else f"{columns}, {check}"
    result = (
        atlas_xaod_dataset()
        .Select("lambda e: e.Jets('jets').Where(lambda j: j.pt() > 30000)")
        .Select(f"lambda jets: {{{fields}}}")
        .value()
    )
    lines = get_lines_of_code(result)
    break_index = find_line_with("break;", lines)
    break_loop = find_open_blocks(lines[:break_index])[-2]
    for consumer in ("push_back(", "+1);"):
        consumer_index = find_line_with(consumer, lines)
        blocks = find_open_blocks(lines[:consumer_index])
        assert blocks[-2].strip().startswith("for (auto &&")
        assert break_loop not in blocks
        assert ">30000" in blocks[-1]
    assert sum("break;" in line for line in lines) == 1


def test_existence_keeps_count_for_flattened_traversal():
    result = (
        atlas_xaod_dataset()
        .Where(
            "lambda e: e.Jets('outer').SelectMany(lambda j: e.Jets('inner')"
            ".Where(lambda k: k.pt() > j.pt())).Count() > 0"
        )
        .Select("lambda e: 1")
        .value()
    )
    lines = get_lines_of_code(result)
    assert any("aggResult" in line for line in lines)
    assert all("break;" not in line for line in lines)


def test_existence_keeps_count_for_an_injected_predicate():
    result = (
        atlas_xaod_dataset()
        .MetaData(
            {
                "metadata_type": "add_cpp_function",
                "name": "jet_clean_llp",
                "include_files": [],
                "arguments": ["jet"],
                "code": ["bool result = m_jetCleaning_llp->keep(*jet)"],
                "return_type": "bool",
            }
        )
        .Where(
            "lambda e: e.Jets('jets')"
            ".Where(lambda j: j.pt() > 30000 and jet_clean_llp(j)).Count() > 0"
        )
        .Select("lambda e: 1")
        .value()
    )
    lines = get_lines_of_code(result)
    assert any("m_jetCleaning_llp->keep" in line for line in lines)
    assert any("aggResult" in line for line in lines)
    assert all("break;" not in line for line in lines)


@pytest.mark.atlas_xaod_runner
def test_existence_preserves_counts_and_all_matches_in_atlas_data(tmp_path):
    import awkward as ak
    import uproot

    from func_adl_xAOD.atlas.xaod import xAODDataset
    from tests.atlas.xaod.config import f_location
    from tests.utils.base import evaluate_root_ttree

    result = (
        xAODDataset(f_location, output_directory=tmp_path)
        .Select(
            lambda e: (
                e.Jets("AntiKt4EMTopoJets").Select(lambda j: j.pt()),
                e.Jets("AntiKt4EMTopoJets").Where(lambda j: j.pt() > 10000),
                e.Jets("AntiKt4EMTopoJets").Where(lambda j: j.pt() < 0),
            )
        )
        .Select(
            lambda collections: (
                collections[0],
                collections[1].Count() > 0,
                collections[2].Count() > 0,
                collections[1].Select(lambda j: j.pt()),
                collections[1].Count(),
            )
        )
    )
    files = evaluate_root_ttree(
        result, "existence.root", "existence", ["all", "found", "empty", "passing", "count"]
    )
    with uproot.open(files[0]) as root_file:
        rows = ak.to_list(root_file["existence"].arrays())
    assert any(len(row["passing"]) > 1 and row["all"][0] == row["passing"][0] for row in rows)
    for row in rows:
        expected = [pt for pt in row["all"] if pt > 10000]
        assert row["passing"] == expected
        assert row["count"] == len(expected)
        assert row["found"] == bool(expected)
        assert not row["empty"]
