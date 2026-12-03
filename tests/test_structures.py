from pathlib import Path
from textwrap import dedent

import ase
import numpy as np
import pytest
from aiida import common, orm, plugins

import aiidalab_widgets_base as awb


@pytest.fixture
def file_upload_change():
    """Simulate a payload when uploading a file"""

    def _file_upload(fname: str, content_string: str) -> dict:
        return {
            "new": (
                {
                    "name": fname,
                    "content": content_string.encode("utf-8"),
                },
            )
        }

    return _file_upload


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_invalid_importers_type(
    structure_data_object,
):
    """Test the `StructureManagerWidget` raises TypeError for invalid importers argument."""

    with pytest.raises(TypeError, match="`importers` argument should be a Sequence"):
        awb.StructureManagerWidget(
            importers=1,
        )


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget_different_number_of_importers_or_editors(
    structure_data_object,
):
    """Test the `StructureManagerWidget` with different number of importers or editors."""

    # No importers or editors
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[],
        editors=[],
        input_structure=None,
    )
    assert structure_manager_widget.input_structure is None
    structure_manager_widget.input_structure = structure_data_object
    assert isinstance(structure_manager_widget.structure, ase.Atoms)

    # One importer, no editors
    upload_from_computer = awb.StructureUploadWidget(title="From computer")
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[
            upload_from_computer,
        ],
        editors=[],
        input_structure=None,
    )
    upload_from_computer.structure = structure_data_object
    assert structure_manager_widget.input_structure.uuid == structure_data_object.uuid

    # No importers, one editor
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[],
        editors=[
            awb.BasicStructureEditor(title="Basic Editor"),
        ],
        input_structure=structure_data_object,
    )
    assert structure_manager_widget.structure is not None

    # Several importers and editors.
    base_editor = awb.BasicStructureEditor(title="Basic Editor")
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[
            awb.StructureUploadWidget(title="From computer"),
            awb.StructureBrowserWidget(title="AiiDA database"),
        ],
        editors=[
            base_editor,
            awb.BasicCellEditor(title="Cell Editor"),
        ],
        viewer=awb.viewers.StructureDataViewer(),
        node_class="StructureData",
    )

    assert structure_manager_widget.structure is None
    structure_manager_widget.input_structure = structure_data_object


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget(structure_data_object):
    """Test the `StructureManagerWidget`."""
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[
            awb.StructureUploadWidget(title="From computer"),
        ],
        editors=[
            awb.BasicStructureEditor(title="Basic Editor"),
        ],
        input_structure=structure_data_object,
    )

    assert structure_manager_widget.structure is not None
    assert isinstance(structure_manager_widget.structure, ase.Atoms)

    # Test the structure periodicity
    assert structure_manager_widget.viewer.periodicity.value == "Periodicity: xyz"

    # Store structure and check that it is stored.
    structure_manager_widget.btn_store.click()
    assert structure_manager_widget.structure_node is not None
    assert structure_manager_widget.structure_node.is_stored
    assert structure_manager_widget.structure_node.pk is not None

    # Try to store the stored structure.
    structure_manager_widget.btn_store.click()
    assert "Already stored" in structure_manager_widget.output.value

    # Simulate the structure modification.
    new_structure = structure_manager_widget.structure.copy()
    new_structure[0].position += [0, 0, 1]

    structure_manager_widget.structure = new_structure
    assert not structure_manager_widget.structure_node.is_stored
    assert np.all(
        structure_manager_widget.structure[0].position == new_structure[0].position
    )

    # Store the modified structure.
    structure_manager_widget.btn_store.click()
    assert structure_manager_widget.structure_node.is_stored

    # Undo the structure modification.
    structure_manager_widget.undo()
    assert np.any(
        structure_manager_widget.structure[0].position != new_structure[0].position
    )
    structure_manager_widget.undo()  # Undo the structure creation.
    assert structure_manager_widget.structure is None


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget_defaults_to_structure_data(structure_data_object):
    """The declared traitlets default must survive the RadioButtons link.

    The trait is only half of it: what matters downstream is that a structure
    stored without an explicit `node_class` really is a `StructureData`.
    """
    widget = awb.StructureManagerWidget(importers=[])
    assert widget.node_class == "StructureData"

    widget.input_structure = structure_data_object.get_ase()
    widget.btn_store.click()
    assert isinstance(widget.structure_node, orm.StructureData)


@pytest.mark.parametrize("node_class", ["StructureData", "CifData"])
def test_structure_manager_widget_honours_explicit_node_class(node_class):
    """An explicit node_class is reflected in the trait."""
    widget = awb.StructureManagerWidget(importers=[], node_class=node_class)
    assert widget.node_class == node_class


def test_structure_manager_widget_rejects_unknown_node_class():
    with pytest.raises(ValueError, match="Unknown data format"):
        awb.StructureManagerWidget(importers=[], node_class="NotAFormat")


def test_structure_manager_widget_stores_viewer_representations_in_extras():
    style_id = awb.viewers.encode_representation_style_id(
        representation_type="spacefill",
        size=2,
        color="red",
        token="stored",
    )
    structure = ase.Atoms(
        symbols=["C", "H"],
        positions=[(0.0, 0.0, 0.0), (0.0, 0.0, 1.1)],
        cell=[5.0, 5.0, 5.0],
        pbc=True,
    )
    structure.set_array(style_id, np.array([1, -1], dtype=int))
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[], input_structure=structure
    )

    # Storing a node mutates it in place, so traitlets sees no change on
    # `structure_node` and the button must be refreshed explicitly.
    assert structure_manager_widget.viewer.btn_store_representations.disabled is True
    structure_manager_widget.btn_store.click()
    assert structure_manager_widget.viewer.btn_store_representations.disabled is False

    stored = structure_manager_widget.structure_node
    assert stored is not None

    assert stored.base.extras.get(awb.viewers.VIEWER_REPRESENTATIONS_EXTRA) == {
        style_id: [1, -1],
    }

    reloaded_widget = awb.StructureManagerWidget(importers=[], input_structure=stored)
    representation_ids = [
        rep.style_id for rep in reloaded_widget.viewer._all_representations
    ]
    assert style_id in representation_ids
    representation = reloaded_widget.viewer._all_representations[
        representation_ids.index(style_id)
    ]
    assert representation.selection.value == "1"
    assert representation.type.value == "spacefill"
    assert representation.size.value == 2
    assert representation.color.value == "red"


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget_store_structure_applies_pending_selection_edit():
    structure = ase.Atoms(
        symbols=["C", "H"],
        positions=[(0.0, 0.0, 0.0), (0.0, 0.0, 1.1)],
        cell=[5.0, 5.0, 5.0],
        pbc=True,
    )
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[], input_structure=structure
    )

    # Edit the selection widget directly, without clicking "Apply representations".
    structure_manager_widget.viewer._all_representations[0].selection.value = "1"
    structure_manager_widget.btn_store.click()

    stored = structure_manager_widget.structure_node
    assert stored is not None
    assert stored.base.extras.get(awb.viewers.VIEWER_REPRESENTATIONS_EXTRA) == {
        structure_manager_widget.viewer._all_representations[0].style_id: [1, -1]
    }


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget_stores_representations_via_calcfunction():
    """Editing a stored input node stores the result through `user_modifications`.

    Representations are written to the extras *before* that calcfunction runs,
    i.e. while the node is still unstored, so pin that they survive it -- and
    that the input node is left untouched.
    """
    structure = ase.Atoms(
        symbols=["C", "H"],
        positions=[(0.0, 0.0, 0.0), (0.0, 0.0, 1.1)],
        cell=[5.0, 5.0, 5.0],
        pbc=True,
    )
    node = orm.StructureData(ase=structure).store()
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[], input_structure=node, node_class="StructureData"
    )

    assert structure_manager_widget.structure is not None
    edited = structure_manager_widget.structure.copy()
    edited.positions[1][2] = 1.3
    structure_manager_widget.structure = edited
    structure_manager_widget.viewer._all_representations[0].selection.value = "1"
    structure_manager_widget.btn_store.click()

    stored = structure_manager_widget.structure_node
    assert stored is not None
    # Assert the store actually completed: `ipw.Button.click()` swallows
    # exceptions, so the extras alone would look right even if it had not.
    assert stored.is_stored
    assert stored.creator is not None
    assert "user_modifications" in stored.creator.process_label

    assert stored.base.extras.get(awb.viewers.VIEWER_REPRESENTATIONS_EXTRA) == {
        structure_manager_widget.viewer._all_representations[0].style_id: [1, -1]
    }
    assert node.base.extras.get(awb.viewers.VIEWER_REPRESENTATIONS_EXTRA, None) is None


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget_updates_stored_representations_extra():
    structure = ase.Atoms(
        symbols=["C", "H"],
        positions=[(0.0, 0.0, 0.0), (0.0, 0.0, 1.1)],
        cell=[5.0, 5.0, 5.0],
        pbc=True,
    )
    node = orm.StructureData(ase=structure).store()
    # `node_class` is explicit: this test is about representation extras, not
    # about which data format the widget defaults to. Without it, the widget
    # would convert `node` into a fresh, unstored node of the default format.
    structure_manager_widget = awb.StructureManagerWidget(
        importers=[], input_structure=node, node_class="StructureData"
    )

    assert structure_manager_widget.btn_store.disabled is True
    assert structure_manager_widget.viewer.btn_store_representations.disabled is False

    structure_manager_widget.viewer._all_representations[0].selection.value = "1"
    structure_manager_widget.viewer.btn_store_representations.click()

    assert node.base.extras.get(awb.viewers.VIEWER_REPRESENTATIONS_EXTRA) == {
        structure_manager_widget.viewer._all_representations[0].style_id: [1, -1]
    }


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_widget_restores_viewer_representations_from_extras():
    style_id = awb.viewers.encode_representation_style_id(
        representation_type="spacefill",
        size=2,
        color="red",
        token="stored",
    )
    structure = ase.Atoms(
        symbols=["C", "H"],
        positions=[(0.0, 0.0, 0.0), (0.0, 0.0, 1.1)],
        cell=[5.0, 5.0, 5.0],
        pbc=True,
    )
    node = orm.StructureData(ase=structure).store()
    node.base.extras.set(awb.viewers.VIEWER_REPRESENTATIONS_EXTRA, {style_id: [1, -1]})

    structure_manager_widget = awb.StructureManagerWidget(
        importers=[], input_structure=node
    )

    representation_ids = [
        rep.style_id for rep in structure_manager_widget.viewer._all_representations
    ]
    assert style_id in representation_ids

    # The CifData branch of `_observe_input_structure` restores representations
    # through a different code path (manual CIF parsing) -- exercise it too.
    cif_node = plugins.DataFactory("core.cif")(ase=structure).store()
    cif_node.base.extras.set(
        awb.viewers.VIEWER_REPRESENTATIONS_EXTRA, {style_id: [1, -1]}
    )
    cif_structure_manager_widget = awb.StructureManagerWidget(
        importers=[], input_structure=cif_node
    )
    cif_representation_ids = [
        rep.style_id for rep in cif_structure_manager_widget.viewer._all_representations
    ]
    assert style_id in cif_representation_ids


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_browser_widget(structure_data_object, monkeypatch):
    """Test the `StructureBrowserWidget`."""
    structure_browser_widget = awb.StructureBrowserWidget()
    assert structure_browser_widget.structure is None

    structure_browser_widget.search()

    # There should be no structures in the database, only the default output "Select structure".
    assert len(structure_browser_widget.results.options) == 1

    # Store the structure and check that it is listed in the widget.
    structure_data_object.store()
    structure_browser_widget.search()
    assert len(structure_browser_widget.results.options) == 2

    # Simulate the structure selection.
    structure_browser_widget.results.value = structure_data_object

    assert structure_browser_widget.structure.uuid == structure_data_object.uuid
    assert structure_browser_widget.pk_input.value == str(structure_data_object.pk)

    # Invalid PK inputs should clear the current selection.
    structure_browser_widget.pk_input.value = "not-a-pk"
    structure_browser_widget._on_load_button_clicked()
    assert structure_browser_widget.structure is None
    assert structure_browser_widget.results.value is False
    assert "Invalid PK" in structure_browser_widget.info.value

    structure_browser_widget.pk_input.value = "0"
    structure_browser_widget._on_load_button_clicked()
    assert structure_browser_widget.structure is None
    assert structure_browser_widget.results.value is False
    assert "Invalid PK" in structure_browser_widget.info.value

    # Simulate loading a structure directly by PK.
    structure_browser_widget.pk_input.value = str(structure_data_object.pk)
    structure_browser_widget._on_load_button_clicked()

    assert structure_browser_widget.structure.uuid == structure_data_object.uuid
    assert structure_browser_widget.results.value.uuid == structure_data_object.uuid
    assert structure_browser_widget.info.value == ""

    # Loading by PK should respect the configured query types.
    int_node = orm.Int(1).store()
    # `pk` is typed `int | None`; a stored node always has one.
    assert int_node.pk is not None
    structure_browser_widget.pk_input.value = str(int_node.pk)
    structure_browser_widget._on_load_button_clicked()

    assert structure_browser_widget.structure is None
    assert "StructureData, CifData" in structure_browser_widget.info.value

    def raise_not_existent(pk):
        raise common.NotExistent(f"No node with PK={pk}.")

    monkeypatch.setattr(awb.structures.orm, "load_node", raise_not_existent)
    structure_browser_widget.pk_input.value = str(int_node.pk + 1)
    structure_browser_widget._on_load_button_clicked()

    assert structure_browser_widget.structure is None
    assert f"No AiiDA node found for PK={int_node.pk + 1}." in (
        structure_browser_widget.info.value
    )


@pytest.mark.parametrize("add_auxiliary_cell", (False, True))
@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_upload_widget(add_auxiliary_cell, file_upload_change):
    """Test the `StructureUploadWidget`."""
    widget = awb.StructureUploadWidget(add_auxiliary_cell=add_auxiliary_cell)
    assert widget.structure is None

    # Simulate the structure upload.
    fname = "test.xyz"
    fcontent = dedent("""\
        2

        Si 0.0 0.0 0.0
        Si 0.5 0.5 0.5""")

    change = file_upload_change(fname, fcontent)
    widget._on_file_upload(change)

    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "Si2"
    assert np.all(widget.structure[0].position == [0, 0, 0])

    if add_auxiliary_cell:
        cell = widget.structure.cell
        assert all(np.greater(np.diag(cell), [10, 10, 10]))
        assert np.array_equal(cell.angles(), [90.0, 90.0, 90.0])
    else:
        # There should be no cell, which ASE represents with a zero cell
        assert not any(widget.structure.pbc)
        assert not np.any(widget.structure.cell)
        assert not widget.structure.cell.volume


@pytest.mark.parametrize(
    ("fname", "fcontent", "errmsg"),
    (
        ("test.xyz", "2\n\nC 0.0 0.0 0.0", "Frame has 1 atoms, expected 2"),
        ("data.txt", "WTH?", "txt"),
        ("datafile", "WTH?", "Could not guess file type"),
    ),
    ids=["invalid_xyz", "random_txt", "no_extension"],
)
@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_upload_invalid_file(file_upload_change, fname, fcontent, errmsg):
    """Test that `StructureUploadWidget` does not crash
    when invalid files are uploaded.
    """
    widget = awb.StructureUploadWidget()
    change = file_upload_change(fname, fcontent)
    widget._on_file_upload(change=change)
    assert widget.structure is None
    assert f"ERROR: Could not parse file '{fname}'" in widget._status_message.value
    assert errmsg in widget._status_message.value


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_examples_widget():
    """Test the `StructureExamplesWidget`."""
    this_folder = Path(__file__).parent

    widget = awb.StructureExamplesWidget(
        examples=[
            (
                "Silicon oxide",
                this_folder / ".." / "miscellaneous" / "structures" / "SiO2.xyz",
            )
        ]
    )
    assert widget.structure is None

    # Simulate the structure selection.
    widget._select_structure.label = "Silicon oxide"
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "O4Si2"


@pytest.mark.usefixtures("aiida_profile_clean")
def test_smiles_widget():
    """Test the `SmilesWidget`."""
    widget = awb.SmilesWidget()
    assert widget.structure is None

    # Simulate the structure generation.
    widget.smiles.value = "C"
    widget._on_button_pressed()
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "CH4"
    # By default, a rectangular cell is added (10 angstroms in each direction)
    # but PBC is False
    assert not any(widget.structure.pbc)
    cell = widget.structure.cell
    assert all(np.greater(np.diag(cell), [10, 10, 10]))
    assert np.array_equal(cell.angles(), [90.0, 90.0, 90.0])
    molecule_center = (
        widget.structure.positions.min(axis=0) + widget.structure.positions.max(axis=0)
    ) / 2
    assert np.allclose(molecule_center, np.diag(cell) / 2)

    # Regression test that we can generate 1-atom and 2-atom molecules
    widget.smiles.value = "[O]"
    widget._on_button_pressed()
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "O"

    widget.smiles.value = "N#N"
    widget._on_button_pressed()
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "N2"

    # Should not raise for invalid smiles
    widget.smiles.value = "invalid"
    widget._on_button_pressed()
    assert widget.structure is None


@pytest.mark.usefixtures("aiida_profile_clean")
def test_smiles_widget_without_cell():
    """Test the `SmilesWidget`."""
    widget = awb.SmilesWidget(add_auxiliary_cell=False)
    assert widget.structure is None

    # Simulate the structure generation.
    widget.smiles.value = "C"
    widget._on_button_pressed()
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "CH4"
    # There should be no cell, which ASE represents with a zero cell
    assert not any(widget.structure.pbc)
    assert not np.any(widget.structure.cell)
    assert not widget.structure.cell.volume


@pytest.mark.usefixtures("aiida_profile_clean")
def test_smiles_widget_make_ase_preserves_positions():
    """Test that raw SMILES coordinates are not centered before adding a cell."""
    widget = awb.SmilesWidget(add_auxiliary_cell=False)
    positions = np.array([[10.0, 0.0, 0.0], [11.0, 0.0, 0.0]])

    atoms = widget._make_ase(["H", "H"], positions, "[H][H]")

    assert np.allclose(atoms.positions, positions)
    assert not np.any(atoms.cell)


@pytest.mark.parametrize("mmff_status", (None, -1))
def test_smiles_widget_uses_uff_as_fallback(monkeypatch, mmff_status):
    """Use UFF when MMFF94 parameters are missing or setup fails."""
    from rdkit.Chem import AllChem

    calls = []
    monkeypatch.setattr(
        AllChem, "MMFFHasAllMoleculeParams", lambda _: mmff_status is not None
    )
    monkeypatch.setattr(AllChem, "MMFFOptimizeMolecule", lambda *_, **__: mmff_status)
    monkeypatch.setattr(AllChem, "UFFHasAllMoleculeParams", lambda _: True)
    monkeypatch.setattr(
        AllChem,
        "UFFOptimizeMolecule",
        lambda *_, **kwargs: calls.append(kwargs["maxIters"]) or 0,
    )

    widget = awb.SmilesWidget(add_auxiliary_cell=False)
    structure = widget._rdkit_opt("C", steps=123)

    assert structure.get_chemical_formula() == "CH4"
    assert calls == [123]


@pytest.mark.parametrize(
    ("mmff_parameters", "mmff_status", "uff_parameters", "uff_status", "warning"),
    (
        (True, 1, True, 0, "MMFF94 optimization did not converge"),
        (False, None, True, 1, "UFF optimization did not converge"),
        (False, None, False, None, "Missing MMFF94/UFF parameters"),
        (True, -1, False, None, "Missing MMFF94/UFF parameters"),
    ),
)
def test_smiles_widget_force_field_warnings(
    monkeypatch,
    mmff_parameters,
    mmff_status,
    uff_parameters,
    uff_status,
    warning,
):
    """Report missing force fields and optimizations that did not converge."""
    from rdkit.Chem import AllChem

    monkeypatch.setattr(AllChem, "MMFFHasAllMoleculeParams", lambda _: mmff_parameters)
    monkeypatch.setattr(AllChem, "MMFFOptimizeMolecule", lambda *_, **__: mmff_status)
    monkeypatch.setattr(AllChem, "UFFHasAllMoleculeParams", lambda _: uff_parameters)
    monkeypatch.setattr(AllChem, "UFFOptimizeMolecule", lambda *_, **__: uff_status)

    widget = awb.SmilesWidget(add_auxiliary_cell=False)
    structure = widget._rdkit_opt("C", steps=123)

    assert structure.get_chemical_formula() == "CH4"
    assert warning in widget.output.value


def test_smiles_widget_prefers_mmff(monkeypatch):
    """Use MMFF94 without evaluating the UFF fallback when it converges."""
    from rdkit.Chem import AllChem

    calls = []
    monkeypatch.setattr(AllChem, "MMFFHasAllMoleculeParams", lambda _: True)
    monkeypatch.setattr(
        AllChem,
        "MMFFOptimizeMolecule",
        lambda *_, **kwargs: calls.append(kwargs["maxIters"]) or 0,
    )

    def fail_if_called(_):
        raise AssertionError("UFF should not be evaluated after MMFF94 converges")

    monkeypatch.setattr(AllChem, "UFFHasAllMoleculeParams", fail_if_called)

    widget = awb.SmilesWidget(add_auxiliary_cell=False)
    structure = widget._rdkit_opt("C", steps=123)

    assert structure.get_chemical_formula() == "CH4"
    assert calls == [123]
    assert not widget.output.value


def test_smiles_widget_reports_rdkit_failures(monkeypatch):
    """Report invalid input and failed conformer-generation attempts."""
    from rdkit.Chem import AllChem

    widget = awb.SmilesWidget()
    with pytest.raises(ValueError, match="Invalid SMILES"):
        widget._rdkit_opt("invalid", steps=123)

    monkeypatch.setattr(AllChem, "EmbedMolecule", lambda *_, **__: -1)
    assert widget._mol_from_smiles("C") is None
    assert widget.output.value == "RDKit could not generate conformer"


def test_smiles_widget_preserves_warning_after_canonicalization(monkeypatch):
    """Show force-field warnings together with a canonicalized SMILES."""
    from rdkit.Chem import AllChem

    monkeypatch.setattr(AllChem, "MMFFHasAllMoleculeParams", lambda _: False)
    monkeypatch.setattr(AllChem, "UFFHasAllMoleculeParams", lambda _: False)
    widget = awb.SmilesWidget(add_auxiliary_cell=False)

    structure = widget._mol_from_smiles("O=CC=C")

    assert structure is not None
    assert structure.get_chemical_formula() == "C3H4O"
    assert widget.output.value == (
        "Canonical SMILES: C=CC=O<br>RDKit WARNING: Missing MMFF94/UFF parameters"
    )


@pytest.mark.parametrize(
    ("mmff_parameters", "mmff_status", "uff_status", "message"),
    (
        (True, 2, 0, "MMFF94 optimizer returned unexpected status 2"),
        (False, None, -2, "UFF optimizer returned unexpected status -2"),
    ),
)
def test_smiles_widget_rejects_unexpected_optimizer_status(
    monkeypatch,
    mmff_parameters,
    mmff_status,
    uff_status,
    message,
):
    """Reject undocumented optimizer statuses instead of silently continuing."""
    from rdkit.Chem import AllChem

    monkeypatch.setattr(AllChem, "MMFFHasAllMoleculeParams", lambda _: mmff_parameters)
    monkeypatch.setattr(AllChem, "MMFFOptimizeMolecule", lambda *_, **__: mmff_status)
    monkeypatch.setattr(AllChem, "UFFHasAllMoleculeParams", lambda _: True)
    monkeypatch.setattr(AllChem, "UFFOptimizeMolecule", lambda *_, **__: uff_status)

    widget = awb.SmilesWidget(add_auxiliary_cell=False)

    with pytest.raises(ValueError, match=message):
        widget._rdkit_opt("C", steps=123)


def test_smiles_canonicalization():
    """Test the SMILES canonicalization via RdKit."""
    canonicalize = awb.SmilesWidget.canonicalize_smiles

    # Should not change canonical smiles
    assert canonicalize("C") == "C"

    # Should canonicalize this
    canonical = canonicalize("O=CC=C")
    assert canonical == "C=CC=O"

    # Should be idempotent
    assert canonical == canonicalize(canonical)

    # Should raise for invalid smiles
    with pytest.raises(ValueError):
        canonicalize("invalid")
    # There is another failure mode when RDkit mol object is generated
    # but the canonicalization fails. I do not know how to trigger it though.


def test_tough_smiles():
    widget = awb.SmilesWidget()
    assert widget.structure is None
    # Regression test for https://github.com/aiidalab/aiidalab-widgets-base/issues/505
    # Throwing in this non-canonical string should not raise
    widget.smiles.value = "C=CC1=C(C2=CC=C(C3=CC=CC=C3)C=C2)C=C(C=C)C(C4=CC=C(C(C=C5)=CC=C5C(C=C6C=C)=C(C=C)C=C6C7=CC=C(C(C=C8)=CC=C8C(C=C9C=C)=C(C=C)C=C9C%10=CC=CC=C%10)C=C7)C=C4)=C1"
    widget._on_button_pressed()
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "C72H54"

    # Regression test for https://github.com/aiidalab/aiidalab-widgets-base/issues/510
    widget.smiles.value = "CC1=C(C)C(C2=C3C=CC4=C(C5=C(C)C(C)=C(C6=C(C=CC=C7)C7=CC8=C6C=CC=C8)C(C)=C5C)C9=CC=C%10N9[Fe]%11(N%12C(C=CC%12=C(C%13=C(C)C(C)=C(C%14=C(C=CC=C%15)C%15=CC%16=C%14C=CC=C%16)C(C)=C%13C)C%17=CC=C2N%17%11)=C%10C%18=C(C)C(C)=C(C%19=C(C=CC=C%20)C%20=CC%21=C%19C=CC=C%21)C(C)=C%18C)N43)=C(C)C(C)=C1C%22=C(C=CC=C%23)C%23=CC%24=C%22C=CC=C%24"
    widget._on_button_pressed()
    assert isinstance(widget.structure, ase.Atoms)
    assert widget.structure.get_chemical_formula() == "C116H92FeN4"


@pytest.mark.usefixtures("aiida_profile_clean")
def test_basic_cell_editor_widget(structure_data_object):
    """Test the `BasicCellEditor`."""
    widget = awb.BasicCellEditor()
    assert widget.structure is None

    # Set the structure.
    widget.structure = structure_data_object.get_ase()
    assert widget.structure is not None

    assert widget.structure.get_chemical_formula() == "Si2"

    # Convert to conventional cell.
    widget._to_conventional_cell()
    assert widget.structure.get_chemical_formula() == "Si8"

    # Convert to primitive cell.
    widget._to_primitive_cell()
    assert widget.structure.get_chemical_formula() == "Si2"

    # Change the cell parameters.
    widget.cell_parameters.children[2].children[1].value = 10.0
    widget._apply_cell_parameters()
    assert widget.structure.cell.cellpar()[2] == 10.0

    # make supercell using cell transformation
    widget.cell_transformation.children[0].children[0].value = 2
    widget._apply_cell_transformation()
    assert widget.structure.get_chemical_formula() == "Si4"
    # reset the cell transformation matrix
    widget._reset_cell_transformation_matrix()
    assert widget.cell_transformation.children[0].children[0].value == 1


@pytest.mark.usefixtures("aiida_profile_clean")
def test_basic_structure_editor(structure_data_object):
    """Test the `BasicStructureEditor`."""
    widget = awb.BasicStructureEditor()
    assert widget.structure is None

    # Set the structure.
    widget.structure = structure_data_object.get_ase()
    assert widget.structure is not None

    # Set first vector point vector to the first atom.
    widget.selection = [0]
    widget.def_axis_p1()
    assert widget.axis_p1.value == "0.0 0.0 0.0"

    # Set action point to the first atom.
    widget.def_point()
    assert widget.point.value == "0.0 0.0 0.0"

    # Set second vector point vector to the second atom.
    widget.selection = [1]
    widget.def_axis_p2()
    assert widget.axis_p2.value == "1.92 1.11 0.79"

    # Move an atom.
    original_position = widget.structure[
        1
    ].position  # original position of the second atom
    widget.displacement.value = "1.5"  # displacement in Angstrom
    assert np.allclose(
        widget.action_vector, np.array([0.8164966, 0.47140451, 0.33333329]), atol=1e-2
    )
    widget.translate_dr()
    assert np.linalg.norm(widget.structure[1].position - original_position) - 1.5 < 1e-6

    # Move an atom to its original position.
    widget.selection = [1]
    widget.dxyz.value = "{:.8f} {:.8f} {:.8f}".format(*original_position)
    widget.translate_to_xyz()
    assert np.allclose(widget.structure[1].position, original_position)

    # Move an atom by a vector (1, 1, 1).
    widget.selection = [1]
    widget.dxyz.value = "1.0 1.0 1.0"
    widget.translate_dxdydz()
    assert np.allclose(
        widget.structure[1].position, original_position + np.array([1.0, 1.0, 1.0])
    )

    # Copy an atom.
    widget.selection = [1]
    widget.copy_sel()
    assert len(widget.structure) == 3

    # Delete an atom.
    widget.selection = [2]
    widget.remove()
    assert len(widget.structure) == 2

    # Add an atom.
    widget.selection = [1]
    widget.element.value = "C"
    widget.add()
    assert len(widget.structure) == 3
    assert widget.structure[2].symbol == "C"

    # Modify an atom.
    widget.selection = [1]
    widget.element.value = "O"
    widget.mod_element()
    assert widget.structure.get_chemical_formula() == "COSi"

    # Add a ligand.
    widget.ligand.label = "Methyl -CH3"
    widget.selection = [2]
    widget.add()
    assert len(widget.structure) == 7
    assert widget.structure.get_chemical_formula() == "C2H3OSi"


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_preserves_eln_origin_through_edits():
    origin = {
        "eln_instance": "https://openbis.example",
        "eln_type": "openbis",
        "sample_uuid": "20260912123456789-1234",
        "data_type": "MOLECULE",
        "representation": "smiles",
        "structure_fingerprint": "original-fingerprint",
    }
    source = orm.StructureData(
        ase=ase.Atoms("CH4", cell=[10, 10, 10], pbc=False)
    ).store()
    source.base.extras.set("eln", origin)

    widget = awb.StructureManagerWidget(
        importers=[], input_structure=source, node_class="StructureData"
    )
    assert widget.structure is not None
    assert widget.structure.info["eln"] == origin

    edited = widget.structure.copy()
    edited.positions[0, 0] += 0.25
    widget.structure = edited

    assert widget.structure_node is not None
    assert widget.structure_node.base.extras.get("eln") == origin
    widget.btn_store.click()
    assert widget.structure_node is not None
    assert widget.structure_node.is_stored
    assert widget.structure_node.base.extras.get("eln") == origin
    assert source.base.extras.get("eln") == origin


@pytest.mark.usefixtures("aiida_profile_clean")
def test_structure_manager_copies_eln_origin_from_ase_input():
    origin = {
        "eln_instance": "https://openbis.example",
        "sample_uuid": "20260912123456789-1234",
        "data_type": "ATOMISTIC_MODEL",
    }
    structure = ase.Atoms("Au", cell=[5, 5, 5], pbc=True)
    structure.info["eln"] = origin

    widget = awb.StructureManagerWidget(
        importers=[], input_structure=structure, node_class="StructureData"
    )

    assert widget.structure_node is not None
    assert widget.structure_node.base.extras.get("eln") == origin
