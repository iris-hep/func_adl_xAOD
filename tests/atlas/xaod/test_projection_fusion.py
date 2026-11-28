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
