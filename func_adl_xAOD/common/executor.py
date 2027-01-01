# Drive the translate of the AST from start into a set of files, which one can then do whatever
# is needed to.
import ast
from func_adl_xAOD.common.event_collections import EventCollectionSpecification
from typing import Any, Callable, Dict, List
from func_adl_xAOD.common.meta_data import (
    InjectCodeBlock,
    JobScriptSpecification,
    process_metadata,
)
import os
import sys
from abc import ABC, abstractmethod
from collections import defaultdict, namedtuple
from pathlib import Path
import itertools

import func_adl_xAOD.common.cpp_ast as cpp_ast
import func_adl_xAOD.common.cpp_representation as crep
import jinja2
from func_adl.ast.aggregate_shortcuts import aggregate_node_transformer
from func_adl.ast.func_adl_ast_utils import (
    change_extension_functions_to_calls,
    default_list_of_functions,
    is_call_of,
)
from func_adl.ast.function_simplifier import simplify_chained_calls
from func_adl.ast import extract_metadata
from func_adl_xAOD.common.ast_to_cpp_translator import query_ast_visitor
from func_adl_xAOD.common.cpp_functions import find_known_functions
from func_adl_xAOD.common.util_scope import top_level_scope

ExecutionInfo = namedtuple(
    "ExecutionInfo", "result_rep output_path main_script all_filenames"
)


class _count_aggregate_transformer(aggregate_node_transformer):
    """Keep the origin of counts available to the C++ comparison visitor."""

    def visit_Call(self, node: ast.Call) -> ast.AST:
        result = super().visit_Call(node)
        if len(node.args) == 1 and (is_call_of(node, "Count") or is_call_of(node, "len")):
            result._from_count = True
        return result


class _cpp_source_emitter:
    r"""
    Helper class to emit C++ code as we go
    """

    def __init__(self):
        self._lines_of_query_code = []
        self._indent_level = 0

    def add_line(self, ll):
        "Add a line of code, automatically deal with the indent"
        if ll == "}":
            self._indent_level -= 1

        self._lines_of_query_code += [f"{'  ' * self._indent_level}{ll}"]

        if ll == "{":
            self._indent_level += 1

    def lines_of_query_code(self):
        return self._lines_of_query_code


# The following was copied from: https://www.oreilly.com/library/view/python-cookbook/0596001673/ch04s22.html
def _find(pathname: str, matchFunc=os.path.isfile):
    assert len(pathname) > 0
    all_paths = sys.path + ["/usr/local", os.path.dirname(__file__) + "/../../"]
    for dirname in all_paths:
        candidate = os.path.join(dirname, pathname)
        if matchFunc(candidate):
            return candidate
    all_dirs = ",".join(all_paths)
    raise RuntimeError(f"Can't find file '{pathname}'. Looked in {all_dirs}")


def _find_dir(path):
    return _find(path, matchFunc=os.path.isdir)  # type: ignore


def _is_format_request(a: ast.AST) -> bool:
    """Return true if the top level ast is a call to generate a ROOT file output.

    Args:
        ast (ast.AST): AST to check at the top level

    Returns:
        bool: True if the ast is not format agnostic.
    """
    if not isinstance(a, ast.Call):
        raise ValueError(
            f"A func_adl ast must start with a function call. This does not: {cpp_ast.unparse(a)}"
        )
    if not isinstance(a.func, ast.Name):
        raise ValueError(
            f"A func_adl ast must start with a function call to something like Select or AsROOTTTree. This does not: {cpp_ast.unparse(a)}"
        )
    return a.func.id == "ResultTTree"


class executor(ABC):
    def __init__(
        self,
        file_names: list,
        runner_name: str,
        template_dir_name: str,
        method_names: Dict[str, Callable[[ast.Call], ast.Call]],
        extended_md: Dict[str, Any] = {},
    ):
        self._file_names = file_names
        self._runner_name = runner_name
        self._template_dir_name = template_dir_name
        self._method_names = method_names
        self._job_option_blocks = []
        self._inject_blocks: List[InjectCodeBlock] = []
        self._extended_md = extended_md
        self._found_extended_md: Dict[str, List[Any]] = defaultdict(list)

    def extended_md(self, name: str) -> List[Any]:
        "Return all the extended for a given key"
        if name not in self._found_extended_md:
            return []
        return self._found_extended_md[name]

    def add_extended_md(self, extended_md: Dict[str, Any]):
        "Add extended metadata to the executor"
        self._found_extended_md.update(extended_md)

    def _copy_template_file(self, j2_env, info, template_file, final_dir: Path):
        "Copy a file to a final directory"
        j2_env.get_template(template_file).stream(info).dump(
            str(final_dir / template_file)
        )

    def reset(self):
        """Called before any work is done on a new ast. Resets object to ground zero.

        If anyone who inherits has global state, it should be reset here too.

        TODO: The fact this is here is because we are dealing with global variables, either
        the instance variables here or actual global state. We really should not have this.
        Some subtle bugs have already occurred because of this. Especially in running locally
        vs running up in ServiceX.
        """
        # Reset out object
        self._job_option_blocks = []
        self._inject_blocks = []
        self._found_extended_md = {}

        # Reset the type system
        import func_adl_xAOD.common.cpp_types as ctyp

        ctyp.g_method_type_dict = {}

    def apply_ast_transformations(self, a: ast.AST):
        r"""
        Run through all the transformations that we have on tap to be run on the client side.
        Return a (possibly) modified ast.
        """
        # Do tuple resolutions. This might eliminate a whole bunch fo code!
        a, meta_data = extract_metadata(a)
        combined_extended_md: Dict[str, Any] = dict(self._extended_md)
        combined_extended_md.update(self._found_extended_md)
        cpp_functions = process_metadata(meta_data, combined_extended_md)
        # Lambda composition copies member calls and predicates. Keep their
        # origin so nested projection fusion can distinguish a shared source
        # from equivalent expressions written independently.
        for node in ast.walk(a):
            if isinstance(node, ast.Lambda) or (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            ):
                node._projection_origin = id(node)  # type: ignore[attr-defined]
        a = change_extension_functions_to_calls(
            a,
            default_list_of_functions
            + ["ThenBy", "ThenByDescending", "Last", "Skip", "Take"],
        )
        a = _count_aggregate_transformer().visit(a)
        a = simplify_chained_calls().visit(a)
        a = find_known_functions().visit(a)

        # Pull out any extended metadata
        extended_md_types = {type(x): k for k, x in self._extended_md.items()}
        for item in cpp_functions:
            if type(item) in extended_md_types.keys():
                self._found_extended_md[extended_md_types[type(item)]].append(item)

        # Any C++ custom code needs to be threaded into the ast
        method_names = dict(self._method_names)
        method_names.update(
            {
                md.name: (
                    (lambda call_node, md=md: cpp_ast.build_CPPCodeValue(md, call_node))
                    if isinstance(md, cpp_ast.CPPCodeSpecification)  # type: ignore
                    else self.build_collection_callback(md)
                )
                for md in cpp_functions
                if isinstance(
                    md, (cpp_ast.CPPCodeSpecification, EventCollectionSpecification)
                )
            }
        )
        a = cpp_ast.cpp_ast_finder(method_names).visit(a)

        # Save the injection blocks
        self._inject_blocks = [
            md for md in cpp_functions if isinstance(md, InjectCodeBlock)
        ]

        # Pull off any joboption blocks
        for m in cpp_functions:
            if isinstance(m, JobScriptSpecification):
                self._job_option_blocks.append(m)

        # And return the modified ast
        return a

    def _ib_fetch(self, name: str) -> List[str]:
        "Return items from inject code blocks"
        return list(itertools.chain(*[getattr(md, name) for md in self._inject_blocks]))

    @property
    def body_include_files(self) -> List[str]:
        "Return the list of include files for the query.cpp file"
        return self._ib_fetch("body_includes")

    @property
    def header_include_files(self) -> List[str]:
        "Return the list of include files for the header file"
        return self._ib_fetch("header_includes")

    @property
    def private_members(self) -> List[str]:
        "Return the list of private members for the query.cpp file"
        return self._ib_fetch("private_members")

    @property
    def instance_initialization(self) -> List[str]:
        "Return the list of initialziation of instances for the query.cpp file"
        return self._ib_fetch("instance_initialization")

    @property
    def ctor_lines(self) -> List[str]:
        "Return the Lines of C++ to add to the body of the constructor for the query.cpp file"
        return self._ib_fetch("ctor_lines")

    @property
    def link_libraries(self) -> List[str]:
        "Return the items to add to the `CMake LINK_LIBRARIES` list"
        return self._ib_fetch("link_libraries")

    @property
    def initialize_lines(self) -> List[str]:
        "Return the list of include files for the query.cpp file"
        return self._ib_fetch("initialize_lines")

    @abstractmethod
    def build_collection_callback(
        self, metadata: EventCollectionSpecification
    ) -> Callable[[ast.Call], ast.Call]:
        """Given the specification for a collection, build the callback that will replace the AST properly
        when it comes time. These collections are things like Jets, etc., and all off the top level event.
        """

    @abstractmethod
    def get_visitor_obj(self) -> query_ast_visitor:
        """Subclass should return a query ast visitor for the flavor of C++ backend
        implemented.

        Returns:
            query_ast_visitor: The ast visitor that can be used to convert the ast into
            code.
        """

    def add_to_replacement_dict(self) -> Dict[str, Any]:
        """Subclasses can over ride this to add new items to the template
        replacement dict

        Returns:
            Dict[str, Any]: New items to add to the replacement dict
        """
        return {}

    def write_cpp_files(self, ast: ast.AST, output_path: Path) -> ExecutionInfo:
        r"""
        Given the AST generate the C++ files that need to run. Return them along with
        the input files.
        """

        # Find the base file dataset and mark it.
        from func_adl import find_EventDataset

        file = find_EventDataset(ast)
        iterator = crep.cpp_variable(
            "bogus-do-not-use", top_level_scope(), cpp_type=None
        )
        crep.set_rep(
            file, crep.cpp_sequence(iterator, iterator, top_level_scope(), file)
        )

        # Visit the AST to generate the code structure and find out what the
        # result is going to be.
        qv = self.get_visitor_obj()
        result_rep = qv.get_rep(ast) if _is_format_request(ast) else qv.get_as_ROOT(ast)

        # Emit the C++ code into our dictionaries to be used in template generation below.
        query_code = _cpp_source_emitter()
        qv.emit_query(query_code)
        book_code = _cpp_source_emitter()
        qv.emit_book(book_code)
        class_decl_code = qv.class_declaration_code()
        includes = qv.include_files() + self.body_include_files
        link_libraries = qv.link_libraries() + self.link_libraries

        # The replacement dict to pass to the template generator can now be filled
        info = {}
        info["query_code"] = query_code.lines_of_query_code()
        info["class_decl"] = class_decl_code
        info["book_code"] = book_code.lines_of_query_code()
        info["body_include_files"] = includes
        info["header_include_files"] = self.header_include_files
        info["private_members"] = self.private_members
        info["instance_initialization"] = self.instance_initialization
        info["initialize_lines"] = self.initialize_lines
        info["ctor_lines"] = self.ctor_lines
        info["link_libraries"] = link_libraries
        info.update(self.add_to_replacement_dict())

        # We use jinja2 templates. Write out everything.
        template_dir = _find_dir(self._template_dir_name)
        j2_env = jinja2.Environment(loader=jinja2.FileSystemLoader(template_dir))

        for file_name in self._file_names:
            self._copy_template_file(j2_env, info, file_name, output_path)

        (output_path / self._runner_name).chmod(0o755)

        # Reset our object for the next call (e.g. reset global state)
        self.reset()

        # Build the return object.
        return ExecutionInfo(
            result_rep, output_path, self._runner_name, self._file_names
        )
