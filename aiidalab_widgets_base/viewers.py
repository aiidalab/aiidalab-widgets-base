"""Jupyter viewers for AiiDA data objects."""

from __future__ import annotations

import base64
import copy
import csv
import enum
import io
import os
import pathlib
import re
import warnings
from html import escape
from importlib.resources import files

import ase
import ase.cell
import ipywidgets as ipw
import nglview
import numpy as np
import shortuuid
import traitlets as tl
import vapory
from aiida import cmdline, orm
from aiida.orm.nodes.data.structure import _get_dimensionality
from aiida.tools.query.formatting import format_process_state, format_relative_time
from ase.data import colors
from IPython.display import display
from matplotlib.colors import to_rgb

from .dicts import RGB_COLORS, Colors, Radius
from .loaders import LoadingWidget
from .misc import CopyToClipboardButton, ReversePolishNotation
from .utils import (
    _restore_spglib_old_error_handling,
    _set_spglib_old_error_handling,
    ase2spglib,
    list_to_string_range,
    string_range_to_list,
)

AIIDA_VIEWER_MAPPING = {}
DICT_VIEWER_HEADERS = ("Key", "Value")
DICT_VIEWER_TABLE_STYLE = """
<style>
    .df { border: none; }
    .df tbody tr:nth-child(odd) { background-color: #e5e7e9; }
    .df tbody tr:nth-child(odd):hover { background-color: #f5b7b1; }
    .df tbody tr:nth-child(even):hover { background-color: #f5b7b1; }
    .df tbody td { min-width: 300px; text-align: center; border: none; white-space: pre-wrap; word-break: break-word; }
    .df th { text-align: center; border: none; border-bottom: 1px solid black; }
</style>
"""


def _normalize_dict_viewer_rows(data):
    return [(str(key), str(value)) for key, value in sorted(data.items())]


def _render_dict_viewer_table(rows):
    headers = "".join(f"<th>{escape(header)}</th>" for header in DICT_VIEWER_HEADERS)
    body = "".join(
        (f"<tr><td>{escape(key)}</td><td>{escape(value)}</td></tr>")
        for key, value in rows
    )
    return (
        DICT_VIEWER_TABLE_STYLE
        + '<table class="df"><thead><tr>'
        + headers
        + "</tr></thead><tbody>"
        + body
        + "</tbody></table>"
    )


def _prepare_dict_viewer_csv_payload(rows):
    handle = io.StringIO(newline="")
    writer = csv.writer(handle, lineterminator="\n")
    writer.writerow(DICT_VIEWER_HEADERS)
    writer.writerows(rows)
    return base64.b64encode(handle.getvalue().encode()).decode()


def register_viewer_widget(key):
    """Register widget as a viewer for the given key."""

    def registration_decorator(widget):
        AIIDA_VIEWER_MAPPING[key] = widget
        return widget

    return registration_decorator


def viewer(obj, **kwargs):
    """Display AiiDA data types in Jupyter notebooks.

    Returns the object itself if the viewer wasn't found."""
    if not isinstance(obj, orm.Node):  # only working with AiiDA nodes
        warnings.warn(
            f"This viewer works only with AiiDA objects, got {type(obj)}", stacklevel=2
        )
        return obj

    _viewer = AIIDA_VIEWER_MAPPING.get(obj.node_type)
    if isinstance(obj, orm.ProcessNode):
        # Allow to register specific viewers based on obj.process_type
        _viewer = AIIDA_VIEWER_MAPPING.get(obj.process_type, _viewer)

    if _viewer:
        return _viewer(obj, **kwargs)
    else:
        # No viewer registered for this type, return object itself
        return obj


class AiidaNodeViewWidget(ipw.VBox):
    node = tl.Instance(orm.Node, allow_none=True)

    def __init__(self, **kwargs):
        self._output = ipw.HTML()
        self.node_views = {}
        self.node_view_loading_message = LoadingWidget("Loading node view")
        super().__init__(**kwargs)
        self.add_class("aiida-node-view-widget")

    @tl.observe("node")
    def _observe_node(self, change):
        node = change["new"]
        if node == change["old"]:
            return
        if not node:
            self._output.value = ""
            self.children = []
            return

        if node.uuid in self.node_views:
            self.children = [self.node_views[node.uuid]]
            return
        self.children = [self.node_view_loading_message]
        node_view = viewer(node)
        if isinstance(node_view, ipw.DOMWidget):
            self.node_views[node.uuid] = node_view
            self.children = [node_view]
        else:
            self._output.value = f"<pre>{escape(str(node_view))}</pre>"
            self.children = [self._output]


@register_viewer_widget("data.core.dict.Dict.")
class DictViewer(ipw.VBox):
    value = tl.Unicode()
    """Viewer class for Dict object.

    :param parameter: Dict object to be viewed
    :type parameter: Dict
    :param downloadable: If True, add link/button to download the content of the object
    :type downloadable: bool"""

    def __init__(self, parameter, downloadable=True, **kwargs):
        self.widget = ipw.HTML()
        ipw.dlink((self, "value"), (self.widget, "value"))
        rows = _normalize_dict_viewer_rows(parameter.get_dict())
        self.value = _render_dict_viewer_table(rows)
        if downloadable:
            payload = _prepare_dict_viewer_csv_payload(rows)
            fname = f"{parameter.pk}.csv"
            self.value += f"""Download table in csv format: <a download="{fname}"
            href="data:text/csv;base64,{payload}" target="_blank">{fname}</a>"""

        super().__init__([self.widget], **kwargs)


_DEFAULT_REPRESENTATION_PREFIX = "_aiidalab_viewer_representation_"
VIEWER_REPRESENTATIONS_EXTRA = "aiidalab_viewer_representations"
_DEFAULT_REPRESENTATION_STYLE_ID = f"{_DEFAULT_REPRESENTATION_PREFIX}default"


class _AtomMarker(enum.IntEnum):
    IN = 1  # Atom is included in the representation.
    OUT = -1  # Atom is excluded from the representation.
    UNASSIGNED = 0  # Atom is unassigned to any representation. Temporary state.


_REPRESENTATION_STYLE_PATTERN = re.compile(
    rf"^{_DEFAULT_REPRESENTATION_PREFIX}"
    r"(?P<representation_type>ballstick|spacefill)_"
    r"r(?P<size>\d+(?:\.\d+)?(?:e[+-]?\d+)?)_"
    r"(?P<color>[A-Za-z0-9]+)_"
    r"(?P<token>[A-Za-z0-9]+)$"
)


def encode_representation_style_id(
    prefix: str = _DEFAULT_REPRESENTATION_PREFIX,
    *,
    representation_type: str = "ballstick",
    size: float = 3,
    color: str = "element",
    token: str | None = None,
) -> str:
    """Build an extxyz-safe representation array name with style metadata."""
    size_token = f"{float(size):g}"
    unique_token = token if token is not None else shortuuid.uuid()
    return f"{prefix}{representation_type}_r{size_token}_{color}_{unique_token}"


def parse_representation_style_id(style_id: str) -> dict | None:
    """Parse style metadata encoded in a representation array name.

    A name that carries no style metadata returns ``None``: the representation is
    then displayed with the default settings, and its array is renamed into the
    encoded form the next time the representation is applied.
    """
    match = _REPRESENTATION_STYLE_PATTERN.match(style_id)
    if match is None:
        return None
    return {
        "representation_type": match.group("representation_type"),
        "size": float(match.group("size")),
        "color": match.group("color"),
        "token": match.group("token"),
    }


class NglViewerRepresentation(ipw.HBox):
    """This class represents the parameters for displaying a structure in NGLViewer.

    It is utilized in the structure viewer, where multiple representations can be defined,
    each specifying how to visually represent a particular subset of atoms.
    """

    viewer_class = None  # The structure viewer class that contains this representation.

    def __init__(self, style_id, indices=None):
        """Initialize the representation.

        style_id: str
            Unique identifier for the representation, encoding its display style.
        indices: list
            List of indices to be displayed.
        """

        self.style_id = style_id
        style_metadata = parse_representation_style_id(style_id)
        self._style_token = (
            style_metadata["token"] if style_metadata is not None else shortuuid.uuid()
        )

        self.show = ipw.Checkbox(
            value=True,
            layout={"width": "40px"},
            style={"description_width": "0px"},
            disabled=False,
        )

        self.selection = ipw.Text(
            value=list_to_string_range(indices, shift=1) if indices is not None else "",
            layout={"width": "80px"},
            style={"description_width": "0px"},
        )
        self.type = ipw.Dropdown(
            options=["ballstick", "spacefill"],
            value="ballstick",
            disabled=False,
            layout={"width": "100px"},
            style={"description_width": "0px"},
        )
        self.size = ipw.BoundedFloatText(
            value=3,
            min=0,
            layout={"width": "40px"},
            style={"description_width": "0px"},
        )
        self.color = ipw.Dropdown(
            options=["element", "red", "green", "blue", "yellow", "orange", "purple"],
            value="element",
            disabled=False,
            layout={"width": "80px"},
            style={"description_width": "initial"},
        )
        if style_metadata is not None:
            self.type.value = style_metadata["representation_type"]
            self.size.value = style_metadata["size"]
            if style_metadata["color"] in self.color.options:
                self.color.value = style_metadata["color"]

        # Delete button.
        self.delete_button = ipw.Button(
            description="",
            icon="trash",
            button_style="danger",
            layout={
                "width": "50px",
                "visibility": "hidden",
            },
        )
        self.delete_button.on_click(self.delete_myself)

        super().__init__(
            children=[
                self.show,
                self.selection,
                self.type,
                self.size,
                self.color,
                self.delete_button,
            ]
        )

    def delete_myself(self, _):
        self.viewer_class.delete_representation(self)

    def sync_myself_to_array_from_atoms_object(self, structure: ase.Atoms | None):
        """Update representation from the structure object."""
        if structure and self.style_id in structure.arrays:
            self.selection.value = list_to_string_range(
                np.where(self.atoms_in_representation(structure))[0], shift=1
            )

    def _refresh_style_id_from_widget_values(self, structure: ase.Atoms | None):
        """Keep encoded style ids aligned with the current representation widgets."""
        if self.viewer_class is None:
            return
        new_style_id = encode_representation_style_id(
            self.viewer_class.REPRESENTATION_PREFIX,
            representation_type=self.type.value,
            size=self.size.value,
            color=self.color.value,
            token=self._style_token,
        )
        if new_style_id == self.style_id:
            return
        old_style_id = self.style_id
        self.style_id = new_style_id
        if structure and old_style_id in structure.arrays:
            del structure.arrays[old_style_id]

    def add_myself_to_atoms_object(self, structure: ase.Atoms | None):
        """Add representation array to the structure object. If the array already exists, update it."""
        if structure:
            self._refresh_style_id_from_widget_values(structure)
            array_representation = np.full(len(structure), _AtomMarker.OUT, dtype=int)
            selection = np.array(
                string_range_to_list(self.selection.value, shift=-1)[0], dtype=int
            )
            # Only attempt to display the existing atoms.
            array_representation[selection[selection < len(structure)]] = _AtomMarker.IN
            structure.set_array(self.style_id, array_representation)

    def atoms_in_representation(self, structure: ase.Atoms | None = None):
        """Return an array of booleans indicating which atoms are present in the representation."""
        if structure and self.style_id in structure.arrays:
            return structure.arrays[self.style_id] == _AtomMarker.IN
        natoms = 0 if not structure else len(structure)
        return np.zeros(natoms, dtype=bool)

    def nglview_parameters(self, indices):
        """Return the parameters dictionary of a representation."""
        nglview_parameters_dict = {
            "type": "spacefill",
            "params": {
                "sele": "@" + ",".join(map(str, indices))
                if len(indices) > 0
                else "none",
                "opacity": 1,
                "color": self.color.value,
            },
        }
        if self.type.value == "ballstick":
            nglview_parameters_dict["params"]["radiusScale"] = self.size.value * 0.08
        elif self.type.value == "spacefill":
            nglview_parameters_dict["params"]["radiusScale"] = self.size.value * 0.25

        return nglview_parameters_dict


class _StructureDataBaseViewer(ipw.VBox):
    """Base viewer class for AiiDA structure or trajectory objects.

    Traits:
        _all_representations: list, containing all the representations of the structure.
        input_selection: list used mostly by external tools to populate the selection field.
        selection: list of currently selected atoms.
        displayed_selection: list of currently displayed atoms in the displayed structure, which also includes super-cell.
        supercell: list of supercell dimensions.
        cell: ase.cell.Cell object.
        structure_node: the AiiDA node backing the displayed structure, if any. Kept in sync
            by the owner (e.g. `StructureManagerWidget`) or auto-populated when an AiiDA node
            is assigned directly to `structure`.
    """

    _all_representations = tl.List()
    input_selection = tl.List(tl.Int(), allow_none=True)
    selection = tl.List(tl.Int())
    displayed_selection = tl.List(tl.Int())
    supercell = tl.List(tl.Int())
    cell = tl.Instance(ase.cell.Cell, allow_none=True)
    structure_node = tl.Instance(orm.Data, allow_none=True, default_value=None)
    DEFAULT_SELECTION_OPACITY = 0.2
    DEFAULT_SELECTION_RADIUS = 6
    DEFAULT_SELECTION_COLOR = "green"
    REPRESENTATION_PREFIX = _DEFAULT_REPRESENTATION_PREFIX
    DEFAULT_VIEW_ORIENTATION = [
        -1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        -1.0,
        0.0,
        0.0,
        0.0,
        0.0,
        1.0,
    ]
    _CELL_LABELS = {
        1: ["length", "Å"],
        2: ["area", "Å²"],
        3: ["volume", "Å³"],
    }

    show_axes = tl.Bool(False)

    def __init__(
        self,
        configure_view=True,
        configuration_tabs=None,
        default_camera="orthographic",
        **kwargs,
    ):
        """Initialize the viewer.

        :param configure_view: If True, add configuration tabs (deprecated).
        :param configuration_tabs: List of configuration tabs (default: ["Selection", "Appearance", "Cell", "Download"]).
        :param default_camera: default camera (orthographic|perspective), can be changed in the Appearance tab.
        """
        # Defining viewer box.
        self.show_axes = kwargs.pop("show_axes", self.show_axes)
        self._axes_component = None

        # Nglviwer
        self._viewer = nglview.NGLWidget()
        self._viewer.camera = default_camera
        self._viewer.observe(self._on_atom_click, names="picked")
        self._viewer.stage.set_parameters(mouse_preset="pymol")

        view_box = ipw.VBox([self._viewer])
        view_box.add_class("view-box")

        configuration_tabs_map = {
            "Cell": self._cell_tab(),
            "Selection": self._selection_tab(),
            "Appearance": self._appearance_tab(),
            "Download": self._download_tab(),
        }

        if configure_view is not True:
            warnings.warn(
                "`configure_view` is deprecated, please use `configuration_tabs` instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            if not configure_view:
                configuration_tabs.clear()

        # Constructing configuration box
        if configuration_tabs is None:
            configuration_tabs = ["Selection", "Appearance", "Cell", "Download"]
        if len(configuration_tabs) != 0:
            self.configuration_box = ipw.Tab(
                layout=ipw.Layout(flex="1 1 auto", width="auto")
            )
            self.configuration_box.children = [
                configuration_tabs_map[tab_title] for tab_title in configuration_tabs
            ]

            for i, title in enumerate(configuration_tabs):
                self.configuration_box.set_title(i, title)
            children = [ipw.HBox([view_box, self.configuration_box])]
            view_box.layout = {"width": "60%"}
        else:
            children = [view_box]

        if "children" in kwargs:
            children += kwargs.pop("children")

        super().__init__(children, **kwargs)

        # A frontend view can first be mounted inside a hidden tab or accordion.
        # Resize it after browser layout, including reconstructed NGL views.
        self._viewer._remote_call(
            "executeCode",
            target="Widget",
            args=[
                files("aiidalab_widgets_base")
                .joinpath("static/structure_viewport.js")
                .read_text(encoding="utf-8")
            ],
            fire_embed=True,
        )

    def _selection_tab(self):
        """Defining the selection tab."""

        # 1. Selected atoms.
        self._selected_atoms = ipw.Text(
            description="Select atoms:",
            value="",
            style={"description_width": "initial"},
        )

        # 2. Copy to clipboard
        copy_to_clipboard = CopyToClipboardButton(description="Copy to clipboard")
        tl.link((self._selected_atoms, "value"), (copy_to_clipboard, "value"))

        # 3. Informing about wrong syntax.
        self.wrong_syntax = ipw.HTML(
            value="""<i class="fa fa-times" style="color:red;font-size:2em;" ></i> wrong syntax""",
            layout={"visibility": "hidden"},
        )

        # 4. Button to clear selection.
        clear_selection = ipw.Button(description="Clear selection")
        clear_selection.on_click(
            lambda _: self.set_trait("displayed_selection", [])
        )  # lambda cannot contain assignments

        # 5. Button to apply selection
        apply_displayed_selection = ipw.Button(description="Apply selection")
        apply_displayed_selection.on_click(self.apply_displayed_selection)

        self.selection_info = ipw.HTML()

        return ipw.VBox(
            [
                ipw.HBox([self._selected_atoms, self.wrong_syntax]),
                ipw.HTML(
                    value="""
                <p style="font-weight:800;">You can either specify ranges:
                    <font style="font-style:italic;font-weight:400;">1 5..8 10</font>
                </p>
                <p style="font-weight:800;">or expressions:
                    <font style="font-style:italic;font-weight:400;">(x>1 and name not [N,O]) or d_from [1,1,1]>2 or id>=10</font>
                </p>"""
                ),
                ipw.HBox(
                    [copy_to_clipboard, clear_selection, apply_displayed_selection]
                ),
                self.selection_info,
            ]
        )

    def _appearance_tab(self):
        """Defining the appearance tab."""

        # 1. Supercell
        def change_supercell(_=None):
            self.supercell = [
                _supercell[0].value,
                _supercell[1].value,
                _supercell[2].value,
            ]

        _supercell = [
            ipw.BoundedIntText(value=1, min=1, layout={"width": "40px"}),
            ipw.BoundedIntText(value=1, min=1, layout={"width": "40px"}),
            ipw.BoundedIntText(value=1, min=1, layout={"width": "40px"}),
        ]
        for elem in _supercell:
            elem.observe(change_supercell, names="value")
        supercell_selector = ipw.HBox(
            [
                ipw.HTML(
                    description="Supercell:", style={"description_width": "initial"}
                ),
                *_supercell,
            ]
        )

        # 2. Choose background color.
        background_color = ipw.ColorPicker(
            description="Background",
            style={"description_width": "initial"},
            layout={"width": "200px"},
        )
        tl.link((background_color, "value"), (self._viewer, "background"))
        background_color.value = "white"

        # 3. Camera switcher
        camera_type = ipw.ToggleButtons(
            options=[("Orthographic", "orthographic"), ("Perspective", "perspective")],
            description="Camera type:",
            value=self._viewer.camera,
            layout={"align_self": "flex-start"},
            style={"button_width": "115.5px"},
        )

        def change_camera(change):
            self._viewer.camera = change["new"]

        camera_type.observe(change_camera, names="value")

        # 4. Center button.
        center_button = ipw.Button(description="Center molecule")
        center_button.on_click(lambda _: self._viewer.center())

        # 5. Default orientation button.
        default_view_button = ipw.Button(description="Default view", icon="refresh")
        default_view_button.on_click(self.set_default_view)

        # 6. Axes control.
        show_axes = ipw.Checkbox(
            description="Show axes",
            value=self.show_axes,
            indent=False,
            style={"description_width": "initial"},
        )
        tl.link((show_axes, "value"), (self, "show_axes"))

        # 7. representations buttons
        self.representations_header = ipw.HBox(
            [
                ipw.HTML(
                    """<p style="text-align:center">Show</p>""",
                    layout={"width": "40px"},
                ),
                ipw.HTML(
                    """<p style="text-align:center">Atoms</p>""",
                    layout={"width": "80px"},
                ),
                ipw.HTML(
                    """<p style="text-align:center">Type</p>""",
                    layout={"width": "100px"},
                ),
                ipw.HTML(
                    """<p style="text-align:center">Size</p>""",
                    layout={"width": "40px"},
                ),
                ipw.HTML(
                    """<p style="text-align:center">Color</p>""",
                    layout={"width": "80px"},
                ),
                ipw.HTML(
                    """<p style="text-align:center">Delete</p>""",
                    layout={"width": "50px"},
                ),
            ]
        )
        self.atoms_not_represented = ipw.HTML()
        add_new_representation_button = ipw.Button(
            description="Add representation", button_style="info"
        )
        add_new_representation_button.on_click(self._add_representation)

        apply_representations = ipw.Button(description="Apply representations")
        apply_representations.on_click(self._apply_representations)

        self.btn_store_representations = ipw.Button(
            description="Store representations", disabled=True
        )
        self.btn_store_representations.on_click(self.apply_and_store_representations)

        self.representation_output = ipw.VBox()

        # The viewer always holds at least one representation; the last remaining
        # one cannot be deleted.
        self._all_representations = [
            NglViewerRepresentation(
                style_id=encode_representation_style_id(self.REPRESENTATION_PREFIX)
            )
        ]

        representation_accordion = ipw.Accordion(
            children=[
                ipw.VBox(
                    [
                        self.representations_header,
                        self.representation_output,
                        self.atoms_not_represented,
                        ipw.HBox(
                            [
                                apply_representations,
                                add_new_representation_button,
                                self.btn_store_representations,
                            ]
                        ),
                    ]
                )
            ],
        )
        representation_accordion.set_title(0, "Representations")
        representation_accordion.selected_index = None

        info = ipw.HTML("""
            <div style="line-height: 1.5; max-width: 460px; margin: 6px 2px;">
                <b>Note:</b> The supercell settings here are <b>for visualization
                purposes only</b>. To simulate a supercell, open the <b>Edit
                structure</b> panel below, navigate to the <b>Edit cell</b> tab, and
                use the <b>Cell transformation</b> controls.
            </div>
        """)

        return ipw.VBox(
            [
                supercell_selector,
                info,
                background_color,
                camera_type,
                center_button,
                default_view_button,
                show_axes,
                representation_accordion,
            ]
        )

    def _add_representation(
        self, _=None, style_id=None, indices=None, apply: bool = True
    ):
        """Add a representation to the list of representations."""
        self._all_representations = [
            *self._all_representations,
            NglViewerRepresentation(
                style_id=style_id
                or encode_representation_style_id(self.REPRESENTATION_PREFIX),
                indices=indices,
            ),
        ]
        if apply:
            self._apply_representations()

    def delete_representation(self, representation: NglViewerRepresentation):
        try:
            index = self._all_representations.index(representation)
        except ValueError:
            self.representation_add_message.message = f"""<span style="color:red">Error:</span> Rep. {representation} not found."""
            return

        self._all_representations = (
            self._all_representations[:index] + self._all_representations[index + 1 :]
        )

        if representation.style_id in self.structure.arrays:
            del self.structure.arrays[representation.style_id]
        del representation
        self._apply_representations()

    @tl.observe("_all_representations")
    def _observe_all_representations(self, change):
        """Update the list of representations."""
        self.representation_output.children = change["new"]
        if change["new"]:
            self._all_representations[-1].viewer_class = self
        # Deleting the last representation would leave nothing to display.
        deletable = len(change["new"]) > 1
        for representation in change["new"]:
            representation.delete_button.layout.visibility = (
                "visible" if deletable else "hidden"
            )

    def _povray_cylinder(self, v1, v2, radius, color):
        """Create a cylinder for POVRAY."""
        return vapory.Cylinder(
            v1,
            v2,
            radius,
            vapory.Pigment("color", color),
            vapory.Finish("phong", 0.8, "reflection", 0.05),
        )

    def _cylinder(self, v1, v2, radius, color):
        """Create a cylinder for NGLViewer."""
        return (
            "cylinder",
            tuple(v1),
            tuple(v2),
            tuple(color),
            radius,
        )

    def _compute_bonds(self, structure, radius=1.0, color="element", povray=False):
        """Create an list of bonds for the structure."""

        import ase.neighborlist

        bonds = []
        if len(structure) <= 1:
            return []
        # The radius is scaled by 0.04 to have a better visual appearance.
        radius = radius * 0.04

        # The value 1.09 is chosen based on our experience. It is a good compromise between showing too many bonds
        # and not showing bonds that should be there.
        cutoff = ase.neighborlist.natural_cutoffs(structure, mult=1.09)

        ii, bond_vectors = ase.neighborlist.neighbor_list(
            "iD", structure, cutoff, self_interaction=False
        )
        nb = len(ii)
        # bond start position
        v1 = structure.positions[ii]
        # middle position
        v2 = v1 + bond_vectors * 0.5

        # Choose the correct way for computing the cylinder.
        if povray:
            symbols = structure.get_chemical_symbols()
            bonds = [
                self._povray_cylinder(v1[ib], v2[ib], radius, Colors[symbols[ii[ib]]])
                for ib in range(nb)
            ]
        else:
            if color == "element":
                numbers = structure.get_atomic_numbers()
                bonds = [
                    self._cylinder(
                        v1[ib], v2[ib], radius, colors.jmol_colors[numbers[ii[ib]]]
                    )
                    for ib in range(nb)
                ]
            else:
                bonds = [
                    self._cylinder(v1[ib], v2[ib], radius, RGB_COLORS[color])
                    for ib in range(nb)
                ]
        return bonds

    def _apply_representations(self, change=None):
        """Apply the representations to the displayed structure."""
        representation_ids = []

        # Representation can only be applied if a structure is present.
        if self.structure is None:
            return

        # Add existing representations to the structure.
        for representation in self._all_representations:
            representation.add_myself_to_atoms_object(self.structure)
            representation_ids.append(representation.style_id)

        # Remove missing representations from the structure.
        for array in list(self.structure.arrays):
            if (
                array.startswith(self.REPRESENTATION_PREFIX)
                and array not in representation_ids
            ):
                del self.structure.arrays[array]
        self._observe_structure({"new": self.structure})
        self._check_missing_atoms_in_representations()

    def store_representations_in_extras(self):
        """Persist the current viewer representations to `structure_node`'s extras.

        No-op if `structure_node` is unset. Persistence is intentionally not
        automatic on every representation change (see
        `apply_and_store_representations`), so a user's saved representation
        isn't silently overwritten by an experimental one they don't end up
        keeping.
        """
        if self.structure_node is None or self.structure is None:
            return
        representations = {
            key: np.asarray(value, dtype=int).tolist()
            for key, value in self.structure.arrays.items()
            if key.startswith(self.REPRESENTATION_PREFIX)
        }
        if representations:
            self.structure_node.base.extras.set(
                VIEWER_REPRESENTATIONS_EXTRA, representations
            )

    def restore_representations_from_extras(self, node, structure):
        """Bind `structure_node` to `node` and restore its saved representations onto `structure`."""
        self.structure_node = node
        if node is None or structure is None:
            return structure
        # Loading a stored source discards pending style edits as well as
        # geometry edits. Rebuild rows from its extras, not cached controls.
        self._all_representations = [
            NglViewerRepresentation(
                style_id=encode_representation_style_id(self.REPRESENTATION_PREFIX)
            )
        ]
        representations = node.base.extras.get(VIEWER_REPRESENTATIONS_EXTRA, {})
        if not isinstance(representations, dict):
            warnings.warn(
                f"Ignoring '{VIEWER_REPRESENTATIONS_EXTRA}' extra on <{node}>: "
                f"expected a dict, got {type(representations)}.",
                stacklevel=2,
            )
            return structure
        for key, values in representations.items():
            if not str(key).startswith(self.REPRESENTATION_PREFIX):
                continue
            try:
                values = np.asarray(values, dtype=int)
            except (TypeError, ValueError) as exc:
                warnings.warn(
                    f"Ignoring stored viewer representation '{key}' on <{node}>: "
                    f"expected an array of integers, got {values!r} ({exc}).",
                    stacklevel=2,
                )
                continue
            if len(values) != len(structure):
                warnings.warn(
                    f"Ignoring stored viewer representation '{key}' on <{node}>: "
                    f"it has {len(values)} atoms, but the structure has {len(structure)}.",
                    stacklevel=2,
                )
                continue
            structure.set_array(key, values)
        return structure

    def apply_and_store_representations(self, _=None):
        """Apply any pending representation edits, then persist them to the node.

        This is the single entry point for "save what I see": the button uses
        it, and so does `StructureManagerWidget.store_structure`.
        """
        self._apply_representations()
        self.store_representations_in_extras()

    def refresh_store_representations_button(self):
        """Enable "Store representations" only once `structure_node` is stored."""
        node = self.structure_node
        self.btn_store_representations.disabled = not (
            node is not None and node.is_stored
        )

    @tl.observe("structure_node")
    def _observe_structure_node_for_store_button(self, change):
        self.refresh_store_representations_button()

    def _check_missing_atoms_in_representations(self):
        missing_atoms = np.zeros(self.natoms)
        for rep in self._all_representations:
            missing_atoms += rep.atoms_in_representation(self.structure)
        missing_atoms = np.where(missing_atoms == 0)[0]
        if len(missing_atoms) > 0:
            self.atoms_not_represented.value = (
                "Atoms excluded from representations: "
                + list_to_string_range(list(missing_atoms), shift=1)
            )
        else:
            self.atoms_not_represented.value = ""

    @tl.observe("cell")
    def _observe_cell(self, _=None):
        import spglib

        # Updtate the Cell and Periodicity.
        if self.cell:
            self.cell_a.value = "<i><b>a</b></i>: {:.4f} {:.4f} {:.4f}".format(
                *self.cell.array[0]
            )
            self.cell_b.value = "<i><b>b</b></i>: {:.4f} {:.4f} {:.4f}".format(
                *self.cell.array[1]
            )
            self.cell_c.value = "<i><b>c</b></i>: {:.4f} {:.4f} {:.4f}".format(
                *self.cell.array[2]
            )

            self.cell_a_length.value = (
                f"|<i><b>a</b></i>|: {self.cell.lengths()[0]:.4f}"
            )
            self.cell_b_length.value = (
                f"|<i><b>b</b></i>|: {self.cell.lengths()[1]:.4f}"
            )
            self.cell_c_length.value = (
                f"|<i><b>c</b></i>|: {self.cell.lengths()[2]:.4f}"
            )

            self.cell_alpha.value = f"&alpha;: {self.cell.angles()[0]:.4f}"
            self.cell_beta.value = f"&beta;: {self.cell.angles()[1]:.4f}"
            self.cell_gamma.value = f"&gamma;: {self.cell.angles()[2]:.4f}"

            spglib_structure = ase2spglib(self.structure)

            old_error_handling = _set_spglib_old_error_handling()
            symmetry_dataset = spglib.get_symmetry_dataset(
                spglib_structure, symprec=1e-5, angle_tolerance=1.0
            )
            _restore_spglib_old_error_handling(old_error_handling)

            periodicity_map = {
                (True, True, True): "xyz",
                (True, False, False): "x",
                (False, True, False): "y",
                (False, False, True): "z",
                (True, True, False): "xy",
                (True, False, True): "xz",
                (False, True, True): "yz",
                (False, False, False): "-",
            }
            if symmetry_dataset is not None:
                self.cell_spacegroup.value = f"Spacegroup: {symmetry_dataset.international} (No.{symmetry_dataset.number})"
                self.cell_hall.value = (
                    f"Hall: {symmetry_dataset.hall} (No.{symmetry_dataset.hall_number})"
                )
            else:
                self.cell_spacegroup.value = "Spacegroup: -"
                self.cell_hall.value = "Hall: -"
            self.periodicity.value = (
                f"Periodicity: {periodicity_map[tuple(self.structure.pbc)]}"
            )
            # Calculate the volume of the cell using the function from orm.StructureData
            dimension_data = _get_dimensionality(self.structure.pbc, self.cell)
            # Determine the label and unit based on dimensionality
            cell_label = self._CELL_LABELS.get(dimension_data["dim"])
            if cell_label:
                self.cell_volume.value = f"Cell {cell_label[0]}: {dimension_data['value']:.4f} ({cell_label[1]})"
            else:
                self.cell_volume.value = "Cell volume: -"

        else:
            self.cell_a.value = "<i><b>a</b></i>:"
            self.cell_b.value = "<i><b>b</b></i>:"
            self.cell_c.value = "<i><b>c</b></i>:"

            self.cell_a_length.value = "|<i><b>a</b></i>|:"
            self.cell_b_length.value = "|<i><b>b</b></i>|:"
            self.cell_c_length.value = "|<i><b>c</b></i>|:"

            self.cell_alpha.value = "&alpha;:"
            self.cell_beta.value = "&beta;:"
            self.cell_gamma.value = "&gamma;:"

            self.cell_spacegroup.value = ""
            self.cell_hall.value = ""
            self.periodicity.value = ""

    def _cell_tab(self):
        self.cell_a = ipw.HTML()
        self.cell_b = ipw.HTML()
        self.cell_c = ipw.HTML()

        self.cell_a_length = ipw.HTML()
        self.cell_b_length = ipw.HTML()
        self.cell_c_length = ipw.HTML()

        self.cell_alpha = ipw.HTML()
        self.cell_beta = ipw.HTML()
        self.cell_gamma = ipw.HTML()

        self.cell_spacegroup = ipw.HTML()
        self.cell_hall = ipw.HTML()
        self.periodicity = ipw.HTML()

        self.cell_volume = ipw.HTML()

        self._observe_cell()

        return ipw.VBox(
            [
                ipw.HTML("Length unit: angstrom (Å)"),
                ipw.HBox(
                    [
                        ipw.VBox(
                            [
                                ipw.HTML("Cell vectors:"),
                                self.cell_a,
                                self.cell_b,
                                self.cell_c,
                            ]
                        ),
                        ipw.VBox(
                            [
                                ipw.HTML("Сell vectors length:"),
                                self.cell_a_length,
                                self.cell_b_length,
                                self.cell_c_length,
                            ],
                            layout={"margin": "0 0 0 50px"},
                        ),
                    ]
                ),
                ipw.HBox(
                    [
                        ipw.VBox(
                            [
                                ipw.HTML("Angles:"),
                                self.cell_alpha,
                                self.cell_beta,
                                self.cell_gamma,
                            ]
                        ),
                        ipw.VBox(
                            [
                                ipw.HTML("Symmetry information:"),
                                self.cell_spacegroup,
                                self.cell_hall,
                                self.periodicity,
                            ],
                            layout={"margin": "0 0 0 50px"},
                        ),
                    ]
                ),
                self.cell_volume,
            ]
        )

    def _download_tab(self):
        """Defining the download tab."""

        # 1. Choose download file format.
        self.file_format = ipw.Dropdown(
            label="Extended xyz",
            # File extension and format may be different. Therefore, we define both.
            options=(
                ("xyz", {"extension": "xyz", "format": "xyz"}),
                ("cif", {"extension": "cif", "format": "cif"}),
                ("Extended xyz", {"extension": "xyz", "format": "extxyz"}),
                ("xsf", {"extension": "xsf", "format": "xsf"}),
            ),
            layout={"width": "200px"},
            description="File format:",
        )

        # 2. Download button.
        self.download_btn = ipw.Button(description="Download")
        self.download_btn.on_click(self.download)
        self.download_box = ipw.VBox(
            children=[
                ipw.Label("Download as file:"),
                ipw.HBox([self.file_format, self.download_btn]),
            ]
        )

        # 3. Screenshot button
        self.screenshot_btn = ipw.Button(description="Screenshot", icon="camera")
        self.screenshot_btn.on_click(lambda _: self._viewer.download_image())
        self.screenshot_box = ipw.VBox(
            children=[ipw.Label("Create a screenshot:"), self.screenshot_btn]
        )

        # 4. Render a high quality image
        self.render_btn = ipw.Button(description="Render", icon="paint-brush")
        self.render_btn.on_click(self._render_structure)
        self.render_box = ipw.VBox(
            children=[ipw.Label("Render an image with POVRAY:"), self.render_btn]
        )

        return ipw.VBox([self.download_box, self.screenshot_box, self.render_box])

    def _render_structure(self, change=None):
        """Render the structure with POVRAY."""
        from tempfile import TemporaryDirectory

        if not isinstance(self.displayed_structure, ase.Atoms):
            return

        self.render_btn.disabled = True
        omat = np.array(self._viewer._camera_orientation).reshape(4, 4).transpose()

        zfactor = np.linalg.norm(omat[0, 0:3])
        omat[0:3, 0:3] = omat[0:3, 0:3] / zfactor

        bb = copy.deepcopy(self.displayed_structure)
        bb.pbc = (False, False, False)

        for i in bb:
            ixyz = omat[0:3, 0:3].dot(np.array([i.x, i.y, i.z]) + omat[0:3, 3])
            i.x, i.y, i.z = -ixyz[0], ixyz[1], ixyz[2]

        vertices = []

        cell = bb.get_cell()
        vertices.append(np.array([0, 0, 0]))
        vertices.extend(cell)
        vertices.extend(
            [
                cell[0] + cell[1],
                cell[0] + cell[2],
                cell[1] + cell[2],
                cell[0] + cell[1] + cell[2],
            ]
        )

        for n, i in enumerate(vertices):
            ixyz = omat[0:3, 0:3].dot(i + omat[0:3, 3])
            vertices[n] = np.array([-ixyz[0], ixyz[1], ixyz[2]])

        bonds = self._compute_bonds(bb, povray=True)

        edges = []
        for x, i in enumerate(vertices):
            for j in vertices[x + 1 :]:
                if (
                    np.linalg.norm(np.cross(i - j, vertices[1] - vertices[0])) < 0.001
                    or np.linalg.norm(np.cross(i - j, vertices[2] - vertices[0]))
                    < 0.001
                    or np.linalg.norm(np.cross(i - j, vertices[3] - vertices[0]))
                    < 0.001
                ):
                    edge = vapory.Cylinder(
                        i,
                        j,
                        0.06,
                        vapory.Texture(
                            vapory.Pigment(
                                "color", [212 / 255.0, 175 / 255.0, 55 / 255.0]
                            )
                        ),
                        vapory.Finish("phong", 0.9, "reflection", 0.01),
                    )
                    edges.append(edge)

        camera = vapory.Camera(
            "perspective",
            "location",
            [0, 0, -zfactor / 1.5],
            "look_at",
            [0.0, 0.0, 0.0],
        )
        light = vapory.LightSource([0, 0, -100.0], "color", [1.5, 1.5, 1.5])

        spheres = [
            vapory.Sphere(
                [i.x, i.y, i.z],
                Radius[i.symbol],
                vapory.Texture(vapory.Pigment("color", np.array(Colors[i.symbol]))),
                vapory.Finish("phong", 0.9, "reflection", 0.05),
            )
            for i in bb
        ]

        objects = [
            light,
            *spheres,
            *edges,
            *bonds,
            vapory.Background("color", np.array(to_rgb(self._viewer.background))),
        ]

        scene = vapory.Scene(camera, objects=objects)
        fname = bb.get_chemical_formula() + ".png"

        with TemporaryDirectory() as tmpdir:
            cwd = pathlib.Path.cwd()
            try:
                os.chdir(tmpdir)
                scene.render(
                    fname,
                    width=2560,
                    height=1440,
                    antialiasing=0.000,
                    quality=11,
                    remove_temp=False,
                )
                with open(fname, "rb") as raw:
                    payload = base64.b64encode(raw.read()).decode()
            finally:
                os.chdir(cwd)

        self._download(payload=payload, filename=fname)
        self.render_btn.disabled = False

    def _on_atom_click(self, _=None):
        """Update selection when clicked on atom."""
        if hasattr(self._viewer, "component_0"):
            # Did not click on atom:
            if "atom1" not in self._viewer.picked:
                return

            index = self._viewer.picked["atom1"]["index"]

            displayed_selection = self.displayed_selection.copy()
            if displayed_selection:
                if index not in displayed_selection:
                    displayed_selection.append(index)
                else:
                    displayed_selection.remove(index)
            else:
                displayed_selection = [index]
            self.displayed_selection = displayed_selection

    def highlight_atoms(
        self,
        list_of_atoms,
    ):
        """Highlighting atoms according to the provided list."""
        if not hasattr(self._viewer, "component_0"):
            return

        # Create the dictionaries for highlight_representations.
        for i, representation in enumerate(self._all_representations):
            # First remove the previous highlight_representation.
            self._viewer._remove_representations_by_name(
                repr_name=f"highlight_representation_{i}", component=0
            )

            # Then add the new one if needed.
            indices = np.intersect1d(
                list_of_atoms,
                np.where(
                    representation.atoms_in_representation(self.displayed_structure)
                )[0],
            )
            if len(indices) > 0:
                params = representation.nglview_parameters(indices)
                params["params"]["name"] = f"highlight_representation_{i}"
                params["params"]["opacity"] = 0.8
                params["params"]["color"] = "darkgreen"
                params["params"]["component_index"] = 0

                # Use directly the remote call for more flexibility.
                self._viewer._remote_call(
                    "addRepresentation",
                    target="compList",
                    args=[params["type"]],
                    kwargs=params["params"],
                )

    def remove_viewer_components(self):
        """Remove all components from the viewer."""
        for cid in list(self._viewer._ngl_component_ids):
            self._viewer.remove_component(cid)
        self._axes_component = None

    def _default_view_orientation(self):
        """Return a default rotation while preserving the current camera scale."""
        if len(self._viewer._camera_orientation) != 16:
            return None

        orientation = np.array(self._viewer._camera_orientation).reshape(4, 4)
        scale = np.linalg.norm(orientation[0, :3])
        if scale == 0:
            return None

        default_orientation = np.array(self.DEFAULT_VIEW_ORIENTATION).reshape(4, 4)
        default_orientation[:3, :3] *= scale
        return default_orientation.ravel().tolist()

    def set_default_view(self, _=None):
        """Orient the viewer with x horizontal, y vertical, and z out of screen.

        If the live camera matrix is not yet available (e.g. nothing rendered),
        ``_default_view_orientation`` returns None; we then only re-center.
        """
        orientation = self._default_view_orientation()
        if orientation is not None:
            self._viewer.control.orient(orientation)
        self._viewer.center()

    @tl.observe("show_axes")
    def _observe_show_axes(self, _=None):
        if isinstance(self.displayed_structure, ase.Atoms):
            self._update_axes()

    def _remove_axes(self):
        if getattr(self._axes_component, "id", None) in self._viewer._ngl_component_ids:
            self._viewer.remove_component(self._axes_component)
        self._axes_component = None

    def _update_axes(self):
        self._remove_axes()
        if not self.show_axes or not isinstance(self.displayed_structure, ase.Atoms):
            return

        positions = self.displayed_structure.get_positions()
        cell_lengths = self.displayed_structure.cell.lengths()
        structure_extent = np.ptp(positions, axis=0) if len(positions) else [0, 0, 0]
        # Axis arrows are sized relative to the structure/cell, with a floor
        # so axes stay visible for very small molecules.
        min_extent = 5.0  # Å
        extent = max(np.max(cell_lengths), np.max(structure_extent), min_extent)
        length = 0.2 * extent  # arrow length as a fraction of the extent
        radius = 0.06 * length  # arrow shaft radius
        label_size = 0.35 * length  # axis-label text height
        label_offset = 0.12 * length  # gap between arrow tip and its label
        origin = np.zeros(3)

        # RGB ~ XYZ convention; green/blue darkened for contrast on a light background.
        axes = [
            ("x", np.array([length, 0.0, 0.0]), [1.0, 0.0, 0.0]),  # red (R, G, B)
            (
                "y",
                np.array([0.0, length, 0.0]),
                [0.0, 0.6, 0.0],
            ),  # dark green (R, G, B)
            ("z", np.array([0.0, 0.0, length]), [0.0, 0.2, 1.0]),  # blue-cyan (R, G, B)
        ]
        shapes = []
        for label, vector, color in axes:
            end = origin + vector
            label_position = end + label_offset * vector / np.linalg.norm(vector)
            shapes.append(("arrow", origin.tolist(), end.tolist(), color, radius))
            shapes.append(("text", label_position.tolist(), color, label_size, label))
        self._axes_component = self._viewer._add_shape(shapes, name="axes")

    @tl.default("supercell")
    def _default_supercell(self):
        return [1, 1, 1]

    @tl.observe("input_selection")
    def _observe_input_selection(self, value):
        if value["new"] is None:
            return

        # Exclude everything that is beyond the total number of atoms.
        selection_list = [x for x in value["new"] if x < self.natoms]

        # In the case of a supercell, we need to multiply the selection as well
        multiplier = sum(self.supercell) - 2
        selection_list = [
            x + self.natoms * i for x in selection_list for i in range(multiplier)
        ]

        self.displayed_selection = selection_list

    @tl.observe("displayed_selection")
    def _observe_displayed_selection(self, _=None):
        seen = set()
        seq = [x % self.natoms for x in self.displayed_selection]
        # TODO: This logic seems buggy, expression 'not (x in seen or seen.add(x))' is always true
        # https://github.com/aiidalab/aiidalab-widgets-base/issues/829
        self.selection = [x for x in seq if not (x in seen or seen.add(x))]  # ty: ignore[redundant-condition]
        self.highlight_atoms(self.displayed_selection)

    def apply_displayed_selection(self, _=None):
        """Apply selection specified in the text field."""
        expanded_selection, syntax_ok = string_range_to_list(
            self._selected_atoms.value, shift=-1
        )
        if not syntax_ok:
            try:
                sel = self._parse_advanced_selection(
                    condition=self._selected_atoms.value
                )
                sel = list_to_string_range(sel, shift=1)
                expanded_selection, syntax_ok = string_range_to_list(sel, shift=-1)
            except (IndexError, TypeError, AttributeError):
                syntax_ok = False
                self.wrong_syntax.layout.visibility = "visible"

        if syntax_ok:
            self.wrong_syntax.layout.visibility = "hidden"
            self.displayed_selection = expanded_selection
        else:
            self.wrong_syntax.layout.visibility = "visible"

    def download(self, _=None):
        """Prepare a structure for downloading."""
        payload = self._prepare_payload(self.file_format.value["format"])
        if payload is None:
            return
        suffix = f"pk-{self.pk}" if self.pk else "not-stored"
        self._download(
            payload=payload,
            filename=f"""structure-{suffix}.{self.file_format.value["extension"]}""",
        )

    @staticmethod
    def _download(payload, filename):
        """Download payload as a file named as filename."""
        from IPython.display import Javascript

        javas = Javascript(
            f"""
            var link = document.createElement('a');
            link.href = "data:;base64,{payload}"
            link.download = "{filename}"
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            """
        )
        display(javas)

    def _prepare_payload(self, file_format=None):
        """Prepare binary information."""
        from tempfile import NamedTemporaryFile

        if not self.structure:
            return None

        file_format = file_format if file_format else self.file_format.value["format"]
        with NamedTemporaryFile() as tmp:
            self.structure.write(tmp.name, format=file_format)
            with open(tmp.name, "rb") as raw:
                return base64.b64encode(raw.read()).decode()

    @property
    def thumbnail(self):
        return self._prepare_payload(file_format="png")

    @property
    def natoms(self):
        """Number of atoms in the structure."""
        return 0 if self.structure is None else len(self.structure)


@register_viewer_widget("data.core.cif.CifData.")
@register_viewer_widget("data.core.structure.StructureData.")
class StructureDataViewer(_StructureDataBaseViewer):
    """Viewer class for AiiDA structure objects.

    Attributes:
        structure (Atoms, StructureData, CifData): Trait that contains a structure object,
        which was initially provided to the viewer. It can be either directly set to an
        ASE Atoms object or to AiiDA structure object containing `get_ase()` method.

        displayed_structure (Atoms): Trait that contains a structure object that is
        currently displayed (supercell, for example). The trait is generated automatically
        and can't be set outside of the class.
    """

    structure = tl.Union(
        [
            tl.Instance(ase.Atoms),
            tl.Instance(orm.StructureData),
            tl.Instance(orm.CifData),
        ],
        allow_none=True,
    )
    displayed_structure = tl.Instance(ase.Atoms, allow_none=True, read_only=True)
    pk = tl.Int(allow_none=True)

    def __init__(self, structure=None, **kwargs):
        super().__init__(**kwargs)
        self.add_class("structure-viewer")
        self.structure = structure

    @tl.observe("supercell")
    def _observe_supercell(self, _=None):
        if self.structure is not None:
            self.set_trait(
                "displayed_structure", None
            )  # To make sure the structure is always updated.
            # nglview displays structures by first saving them to a temporary "pdb" file, which necessitates
            # converting the unit cell and atomic positions into a standard form where the a-axis aligns along the x-axis.
            # This transformation can cause discrepancies between the atom positions and custom bonds calculated from the original structure.
            # To mitigate this, we transform the "displayed_structure" into the standard form prior to rendering in nglview.
            # This ensures that nglview's internal handling does not further modify the structure unexpectedly.
            standard_structure = self.structure.copy()
            standard_structure.set_cell(
                self.structure.cell.standard_form()[0], scale_atoms=True
            )
            self.set_trait(
                "displayed_structure", standard_structure.repeat(self.supercell)
            )

    @tl.validate("structure")
    def _valid_structure(self, change):
        """Update structure."""
        structure = change["value"]
        if isinstance(structure, ase.Atoms):
            self.pk = None
        elif isinstance(structure, (orm.StructureData, orm.CifData)):
            self.pk = structure.pk
            structure = self.restore_representations_from_extras(
                structure, structure.get_ase()
            )

        # Seed a representation array if the structure carries none, so that a
        # newly loaded structure is displayed in full. It reuses the style of the
        # first representation, which the viewer always has.
        style_ids = [
            style_id
            for style_id in structure.arrays
            if style_id.startswith(self.REPRESENTATION_PREFIX)
        ]
        if not style_ids:
            style_ids = [self._all_representations[0].style_id]
            structure.set_array(
                style_ids[0], np.full(len(structure), _AtomMarker.IN, dtype=int)
            )

        # Only the first representation displays newly loaded atoms (UNASSIGNED).
        for index, style_id in enumerate(style_ids):
            array = structure.arrays[style_id]
            array[array == _AtomMarker.UNASSIGNED] = (
                _AtomMarker.IN if index == 0 else _AtomMarker.OUT
            )
        return structure  # This also includes the case when the structure is None.

    @tl.observe("structure")
    def _observe_structure(self, change):
        """Update displayed_structure trait after the structure trait has been modified."""
        structure = change["new"]

        self._viewer.clear_representations(component=0)

        if not structure:
            self.set_trait("displayed_structure", None)
            self.set_trait("cell", None)
            return

        # Make sure that the representation arrays from structure are present in the viewer.
        structure_ids = [
            style_id
            for style_id in structure.arrays
            if style_id.startswith(self.REPRESENTATION_PREFIX)
        ]
        representation_ids = [rep.style_id for rep in self._all_representations]

        for style_id in structure_ids:
            try:
                index = representation_ids.index(style_id)
                self._all_representations[index].sync_myself_to_array_from_atoms_object(
                    structure
                )
            except ValueError:
                self._add_representation(
                    style_id=style_id,
                    indices=np.where(structure.arrays[style_id] == _AtomMarker.IN)[0],
                    apply=False,
                )
        # Drop representations that are not present in the new structure.
        # Typically this happens when a different structure is imported/selected.
        self._all_representations = [
            representation
            for representation in self._all_representations
            if representation.style_id in structure_ids
        ]

        self._observe_supercell()  # To trigger an update of the displayed structure
        self.set_trait("cell", structure.cell)

    @tl.observe("displayed_structure")
    def _observe_displayed_structure(self, change):
        """Update the view if displayed_structure trait was modified."""
        with self.hold_trait_notifications():
            self.remove_viewer_components()
            if change["new"]:
                assert self.displayed_structure

                self._viewer.add_component(
                    nglview.ASEStructure(self.displayed_structure),
                    default_representation=False,
                    name="Structure",
                )
                bonds = []
                nglview_params = []
                for representation in self._all_representations:
                    if representation.show.value:
                        indices = np.where(
                            representation.atoms_in_representation(
                                self.displayed_structure
                            )
                        )[0]
                        nglview_params.append(
                            representation.nglview_parameters(indices)
                        )

                        # Add bonds if ballstick representation is used.
                        if representation.type.value == "ballstick":
                            bonds += self._compute_bonds(
                                self.displayed_structure[indices],
                                representation.size.value,
                                representation.color.value,
                            )
                self._viewer.set_representations(nglview_params, component=0)
                self._viewer.add_unitcell()
                self._viewer._add_shape(set(bonds), name="bonds")
                self._update_axes()
                self._viewer.center()
                # In case of a structure with only one atom, the `center()` method will show a black sphere.
                if len(self.displayed_structure) == 1:
                    # get center of mass of the displayed structure
                    com = self.displayed_structure.get_center_of_mass()
                    # The default camera should be in the z direction, so we
                    # shift the center of the control in z direction by 1
                    com[2] -= 1
                    self._viewer.control.center(com)

        self.displayed_selection = []

    def d_from(self, operand):
        point = np.array([float(i) for i in operand[1:-1].split(",")])
        return np.linalg.norm(self.displayed_structure.positions - point, axis=1)

    def name_operator(self, operand):
        """Defining the name operator which will handle atom kind names."""
        if operand.startswith("[") and operand.endswith("]"):
            names = operand[1:-1].split(",")
        elif not operand.endswith("[") and not operand.startswith("]"):
            names = [operand]
        symbols = self.displayed_structure.get_chemical_symbols()
        return np.array([i for i, val in enumerate(symbols) if val in names])

    def not_operator(self, operand):
        """Reverting the selected atoms."""
        if operand.startswith("[") and operand.endswith("]"):
            names = operand[1:-1].split(",")
        elif not operand.endswith("[") and not operand.startswith("]"):
            names = [operand]
        return (
            "["
            + ",".join(
                list(set(self.displayed_structure.get_chemical_symbols()) - set(names))
            )
            + "]"
        )

    def _parse_advanced_selection(self, condition=None):
        """Apply advanced selection specified in the text field."""

        def addition(opa, opb):
            return opa + opb

        def subtraction(opa, opb):
            return opa - opb

        def mult(opa, opb):
            return opa * opb

        def division(opa, opb):
            if isinstance(opb, type(np.array([]))):
                if any(np.abs(opb) < 0.0001):
                    return np.array([])
            elif np.abs(opb) < 0.0001:
                return np.array([])
            return opa / opb

        def power(opa, opb):
            return opa**opb

        def greater(opa, opb):
            return np.where(opa > opb)[0]

        def lower(opa, opb):
            return np.where(opa < opb)[0]

        def equal(opa, opb):
            return np.where(opa == opb)[0]

        def notequal(opa, opb):
            return np.where(opa != opb)[0]

        def greatereq(opa, opb):
            return np.where(opa >= opb)[0]

        def lowereq(opa, opb):
            return np.where(opa <= opb)[0]

        def intersec(opa, opb):
            return np.intersect1d(opa, opb)

        def union(opa, opb):
            return np.union1d(opa, opb)

        assert self.displayed_structure is not None

        operandsdict = {
            "x": self.displayed_structure.positions[:, 0],
            "y": self.displayed_structure.positions[:, 1],
            "z": self.displayed_structure.positions[:, 2],
            "id": np.array([atom.index + 1 for atom in self.displayed_structure]),
        }

        operatorsdict = {
            ">": {
                "function": greater,
                "priority": 0,
                "nargs": 2,
            },
            "<": {
                "function": lower,
                "priority": 0,
                "nargs": 2,
            },
            ">=": {
                "function": greatereq,
                "priority": 0,
                "nargs": 2,
            },
            "<=": {
                "function": lowereq,
                "priority": 0,
                "nargs": 2,
            },
            "and": {
                "function": intersec,
                "priority": -1,
                "nargs": 2,
            },
            "or": {
                "function": union,
                "priority": -2,
                "nargs": 2,
            },
            "+": {
                "function": addition,
                "priority": 1,
                "nargs": 2,
            },
            "-": {
                "function": subtraction,
                "priority": 1,
                "nargs": 2,
            },
            "*": {
                "function": mult,
                "priority": 2,
                "nargs": 2,
            },
            "/": {
                "function": division,
                "priority": 2,
                "nargs": 2,
            },
            "^": {
                "function": power,
                "priority": 3,
                "nargs": 2,
            },
            "==": {
                "function": equal,
                "priority": 0,
                "nargs": 2,
            },
            "!=": {
                "function": notequal,
                "priority": 0,
                "nargs": 2,
            },
            "d_from": {
                "function": self.d_from,
                "priority": 11,
                "nargs": 1,
            },  # At the moment the priority is not used.
            "name": {
                "function": self.name_operator,
                "priority": 9,
                "nargs": 1,
            },  # When changed, this should be re-assesed.
            "not": {
                "function": self.not_operator,
                "priority": 10,
                "nargs": 1,
            },
        }

        rpn = ReversePolishNotation(
            operators=operatorsdict, additional_operands=operandsdict
        )
        return list(rpn.execute(expression=condition))

    def create_selection_info(self) -> str:
        """Create information to be displayed with selected atoms"""

        if not self.displayed_structure:
            return ""

        if not self.displayed_selection:
            return ""

        def print_pos(pos):
            return " ".join([str(i) for i in pos.round(2)])

        def add_info(indx, atom):
            return f"<p>Id: {indx + 1}; Symbol: {atom.symbol}; Coordinates: ({print_pos(atom.position)})</p>"

        # Find geometric center.
        geom_center = print_pos(
            np.average(
                self.displayed_structure[self.displayed_selection].get_positions(),
                axis=0,
            )
        )

        info = ""

        # Report coordinates.
        if len(self.displayed_selection) == 1:
            info += add_info(
                self.displayed_selection[0],
                self.displayed_structure[self.displayed_selection[0]],
            )

        # Report coordinates, distance and center.
        elif len(self.displayed_selection) == 2:
            dist = self.displayed_structure.get_distance(*self.displayed_selection)
            distv = self.displayed_structure.get_distance(
                *self.displayed_selection, vector=True
            )
            info += f"<p>Distance: {dist:.2f} Å ({print_pos(distv)})</p>"
            info += add_info(
                self.displayed_selection[0],
                self.displayed_structure[self.displayed_selection[0]],
            )
            info += add_info(
                self.displayed_selection[1],
                self.displayed_structure[self.displayed_selection[1]],
            )

        # Report angle geometric center and normal.
        elif len(self.displayed_selection) == 3:
            angle = self.displayed_structure.get_angle(*self.displayed_selection).round(
                2
            )
            normal = np.cross(
                *self.displayed_structure.get_distances(
                    self.displayed_selection[1],
                    [self.displayed_selection[0], self.displayed_selection[2]],
                    mic=False,
                    vector=True,
                )
            )
            normal = normal / np.linalg.norm(normal)
            info += f"<p>Angle: {angle}&deg;, Normal: ({print_pos(normal)})</p>"

        # Report dihedral angle and geometric center.
        elif len(self.displayed_selection) == 4:
            try:
                dihedral = self.displayed_structure.get_dihedral(
                    *self.displayed_selection
                )
                dihedral_str = f"{dihedral:.3f}"
            except ZeroDivisionError:
                dihedral_str = "nan"
            info += f"<p>Dihedral angle: {dihedral_str}&deg;</p>"

        # Unit and displayed cell atoms' selection.
        info_unit_and_displayed = (
            f"<p>Selected atoms: {list_to_string_range(self.displayed_selection, shift=1)}</p>"
            + f"<p>Selected unit cell atoms: {list_to_string_range(self.selection, shift=1)}</p>"
        )

        return (
            info + f"<p>Geometric center: ({geom_center})</p>" + info_unit_and_displayed
        )

    @tl.observe("displayed_selection")
    def _observe_displayed_selection_2(self, _=None):
        self.selection_info.value = self.create_selection_info()


@register_viewer_widget("data.core.folder.FolderData.")
class FolderDataViewer(ipw.VBox):
    """Viewer class for FolderData object.

    :param folder: FolderData object to be viewed
    :type folder: FolderData
    :param downloadable: If True, add link/button to download the content of the selected file in the folder
    :type downloadable: bool"""

    def __init__(self, folder, downloadable=True, **kwargs):
        self._folder = folder
        self.files = ipw.Dropdown(
            options=[obj.name for obj in self._folder.base.repository.list_objects()],
            description="Select file:",
        )
        self.text = ipw.Textarea(
            value="",
            description="File content:",
            layout={"width": "900px", "height": "300px"},
            disabled=False,
        )
        self.change_file_view()
        self.files.observe(self.change_file_view, names="value")
        children = [self.files, self.text]
        if downloadable:
            self.download_btn = ipw.Button(description="Download")
            self.download_btn.on_click(self.download)
            children.append(self.download_btn)
        super().__init__(children, **kwargs)

    def change_file_view(self, _=None):
        try:
            with self._folder.base.repository.open(self.files.value) as fobj:
                self.text.value = fobj.read()
        except UnicodeDecodeError:
            self.text.value = "[Binary file, preview not available]"

    def download(self, _=None):
        """Download selected file."""
        from IPython.display import Javascript

        # TODO: Preparing large files for download might take a while.
        # Can we do a streaming solution?
        raw_bytes = self._folder.get_object_content(self.files.value, "rb")
        base64_payload = base64.b64encode(raw_bytes).decode()

        javas = Javascript(
            f"""
            var link = document.createElement('a');
            link.href = "data:;base64,{base64_payload}"
            link.download = "{self.files.value}"
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            """
        )
        display(javas)


@register_viewer_widget("process.calculation.calcfunction.CalcFunctionNode.")
@register_viewer_widget("process.calculation.calcjob.CalcJobNode.")
@register_viewer_widget("process.workflow.workfunction.WorkFunctionNode.")
@register_viewer_widget("process.workflow.workchain.WorkChainNode.")
class ProcessNodeViewerWidget(ipw.HTML):
    def __init__(self, process, **kwargs):
        self.process = process

        # Displaying reports only from the selected process,
        # NOT from its descendants.
        report = cmdline.utils.common.get_workchain_report(
            self.process, "REPORT", max_depth=1
        )
        # Filter out the first column with dates
        filtered_report = re.sub(
            r"^[0-9]{4}.*\| ([A-Z]+)\]", r"\1", report, flags=re.MULTILINE
        )
        header = f"""
            Process {process.process_label},
            State: {format_process_state(process.process_state.value)},
            UUID: {process.uuid} (pk: {process.pk})<br>
            Started {format_relative_time(process.ctime)},
            Last modified {format_relative_time(process.mtime)}<br>
        """
        self.value = f"{header}<pre>{filtered_report}</pre>"

        super().__init__(**kwargs)
