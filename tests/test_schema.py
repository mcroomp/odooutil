import base64
import hashlib
import json
import os
from pathlib import Path

import pytest

from odoobase import RpcConnection, RpcRecord
from odooutil import schema
from tests.helpers import ScriptedRpc, partner_field


def arguments(tmp_path: Path, *, apply: bool = False) -> schema.SchemaArgs:
    args = schema.SchemaArgs()
    args.target_url = "https://example.test"
    args.target_db = "example"
    args.command = "field-create"
    args.model = "res.partner"
    args.name = "x_reference"
    args.apply = apply
    args.journal = tmp_path / "journal.json"
    return args


def queue_field_preview(rpc: ScriptedRpc, *, existing: bool = False) -> None:
    rpc.queue("ir.model", "search_read", [{"id": 1, "model": "res.partner", "state": "base"}])
    rpc.queue("ir.model.fields", "search_read", [partner_field()] if existing else [])


def deletion_rows() -> list[RpcRecord]:
    return [
        {"id": 41, "name": "Example A", "active": False, "write_date": "2025-01-02 03:04:05"},
        {"id": 42, "name": "Example B", "active": True, "write_date": "2025-01-02 03:04:05"},
    ]


def queue_deletion_preview(
    rpc: ScriptedRpc,
    rows: list[RpcRecord],
    *,
    relation: bool = False,
    resource: bool = False,
    stale: bool = False,
    stop_after_records: bool = False,
    schema_changed: bool = False,
) -> None:
    rpc.queue("ir.model", "search_read", [{"id": 3, "state": "manual"}])
    rpc.queue(
        "x_example",
        "fields_get",
        {
            "id": {"type": "integer"},
            "name": {"type": "char", "required": schema_changed},
            "active": {"type": "boolean"},
            "write_date": {"type": "datetime"},
        },
    )
    rpc.queue(
        "x_example",
        "search_read",
        [{**row, "write_date": "2025-01-03 03:04:05"} for row in rows] if stale else rows,
    )
    if stale or stop_after_records:
        return
    rpc.queue(
        "ir.model.fields",
        "search_read",
        [{"id": 7, "model": "x_owner", "name": "x_item_id", "ttype": "many2one"}]
        if relation
        else [],
    )
    if relation:
        rpc.queue("x_owner", "search_read", [{"id": 8}])
        return
    rpc.queue(
        "ir.model",
        "search_read",
        [{"id": 9, "model": "ir.attachment"}] if resource else [],
    )
    if resource:
        rpc.queue("ir.attachment", "search_read", [{"id": 10}])
        return
    rpc.queue("ir.module.module", "search_read", [])


def deletion_arguments(tmp_path: Path, rows: list[RpcRecord]) -> schema.SchemaArgs:
    args = arguments(tmp_path, apply=True)
    args.command, args.model = "record-delete", "x_example"
    args.record_ids = [schema.integer(row["id"]) for row in rows]
    args.name = ",".join(map(str, args.record_ids))
    args.allow_data_loss = True
    args.confirm_db = "example"
    return args


@pytest.mark.parametrize("count", [1, 2])
def test_record_deletion_is_previewed_backed_up_and_verified(tmp_path: Path, count: int) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()[:count]
    queue_deletion_preview(rpc, rows)
    queue_deletion_preview(rpc, rows)
    rpc.queue("x_example", "unlink", True)
    rpc.queue("x_example", "search_read", [])
    args = deletion_arguments(tmp_path, rows)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"expected": rows})
    assert not rpc.mutations
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    assert schema.object_dict(journal["plan"])["before"] == rows
    assert len(rpc.mutations) == 1
    assert rpc.mutations[0].args == [args.record_ids]
    assert schema.object_dict(rpc.mutations[0].kwargs["context"])["active_test"] is False
    assert (tmp_path / "journal.json").stat().st_mode & 0o777 == 0o600
    rpc.assert_complete()


@pytest.mark.parametrize("resource", [False, True])
def test_record_deletion_refuses_references(tmp_path: Path, resource: bool) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()
    queue_deletion_preview(rpc, rows, relation=not resource, resource=resource)
    with pytest.raises(ValueError, match="Deletion blocked"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()),
            deletion_arguments(tmp_path, rows),
            {"expected": rows},
        )
    assert not rpc.mutations
    rpc.assert_complete()


def test_record_deletion_rechecks_write_dates_before_unlink(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()
    queue_deletion_preview(rpc, rows)
    queue_deletion_preview(rpc, rows, stale=True)
    args = deletion_arguments(tmp_path, rows)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"expected": rows})
    with pytest.raises(ValueError, match="Expected current value mismatch"):
        schema.apply_plan(client, args, plan)
    assert not rpc.mutations
    assert json.loads((tmp_path / "journal.json").read_text())["status"] == "requires_review"
    rpc.assert_complete()


def test_record_deletion_rechecks_field_schema_before_unlink(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()
    queue_deletion_preview(rpc, rows)
    queue_deletion_preview(rpc, rows, schema_changed=True)
    args = deletion_arguments(tmp_path, rows)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"expected": rows})
    with pytest.raises(ValueError, match="changed since preview"):
        schema.apply_plan(client, args, plan)
    assert not rpc.mutations
    assert json.loads((tmp_path / "journal.json").read_text())["status"] == "requires_review"
    rpc.assert_complete()


def test_record_deletion_failed_readback_retains_journal(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()
    queue_deletion_preview(rpc, rows)
    queue_deletion_preview(rpc, rows)
    rpc.queue("x_example", "unlink", True)
    rpc.queue("x_example", "search_read", rows)
    args = deletion_arguments(tmp_path, rows)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"expected": rows})
    with pytest.raises(ValueError, match="Deletion verification failed"):
        schema.apply_plan(client, args, plan)
    assert len(rpc.mutations) == 1
    assert json.loads((tmp_path / "journal.json").read_text())["status"] == "requires_review"
    rpc.assert_complete()


@pytest.mark.parametrize("wrong_database", [False, True])
def test_record_deletion_api_requires_explicit_data_loss_consent(
    tmp_path: Path, wrong_database: bool
) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()
    queue_deletion_preview(rpc, rows)
    args = deletion_arguments(tmp_path, rows)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"expected": rows})
    if wrong_database:
        args.confirm_db = "different"
    else:
        args.allow_data_loss = False
    with pytest.raises(ValueError, match="data-loss acknowledgement"):
        schema.apply_plan(client, args, plan)
    assert not (tmp_path / "journal.json").exists()
    assert not rpc.mutations
    rpc.assert_complete()


def test_record_deletion_requires_explicit_write_date_snapshot(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rows = deletion_rows()
    queue_deletion_preview(rpc, rows, stop_after_records=True)
    with pytest.raises(ValueError, match="requires write_date"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()),
            deletion_arguments(tmp_path, rows),
            {
                "expected": [
                    {key: value for key, value in row.items() if key != "write_date"}
                    for row in rows
                ]
            },
        )
    assert not rpc.mutations
    rpc.assert_complete()


def batch_create_values() -> list[RpcRecord]:
    return [
        {"name": "Example A", "parent_id": 7, "comment": False},
        {"name": "Example B", "parent_id": 8, "comment": "Description"},
    ]


def queue_batch_create_preview(
    rpc: ScriptedRpc, *, missing_reference: bool = False, stop_after_first: bool = False
) -> None:
    rpc.queue(
        "x_example",
        "fields_get",
        {
            "name": {"type": "char", "required": True},
            "parent_id": {"type": "many2one", "relation": "res.partner"},
            "comment": {"type": "text"},
            "write_date": {"type": "datetime"},
        },
    )
    rpc.queue("res.partner", "search_read", [{"id": 7}])
    rpc.queue("ir.module.module", "search_read", [])
    if not stop_after_first:
        rpc.queue(
            "res.partner",
            "search_read",
            [{"id": 7}] if missing_reference else [{"id": 7}, {"id": 8}],
        )


@pytest.mark.parametrize("apply", [False, True])
def test_batch_creation_validates_every_row_and_verifies_native_ids(
    tmp_path: Path, apply: bool
) -> None:
    rpc = ScriptedRpc()
    values = batch_create_values()
    queue_batch_create_preview(rpc)
    args = arguments(tmp_path, apply=apply)
    args.command, args.model = "record-create-batch", "x_example"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"values": values})
    assert not rpc.mutations
    if apply:
        queue_batch_create_preview(rpc)
        rpc.queue("x_example", "create", [41, 42])
        rpc.queue(
            "x_example",
            "search_read",
            [
                {**row, "id": identifier, "parent_id": [row["parent_id"], "Duplicate label"]}
                for row, identifier in zip(values, [41, 42], strict=True)
            ],
        )
        journal = schema.apply_plan(client, args, plan)
        assert journal["status"] == "verified"
        assert journal["result"] == [41, 42]
        assert len(rpc.mutations) == 1
        assert rpc.mutations[0].args == [values]
    rpc.assert_complete()


def test_batch_creation_rejects_missing_references_outside_first_row(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_batch_create_preview(rpc, missing_reference=True)
    args = arguments(tmp_path)
    args.command, args.model = "record-create-batch", "x_example"
    with pytest.raises(ValueError, match="batch references"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()), args, {"values": batch_create_values()}
        )
    assert not rpc.mutations
    rpc.assert_complete()


def test_batch_creation_checks_required_values_outside_first_row(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_batch_create_preview(rpc, stop_after_first=True)
    args = arguments(tmp_path)
    args.command, args.model = "record-create-batch", "x_example"
    values = batch_create_values()
    values[1]["name"] = False
    with pytest.raises(ValueError, match="required field"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, {"values": values})
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("response", [[41], [41, 41]])
def test_batch_creation_uncertain_ids_never_retry_or_delete(
    tmp_path: Path, response: list[int]
) -> None:
    rpc = ScriptedRpc()
    queue_batch_create_preview(rpc)
    queue_batch_create_preview(rpc)
    rpc.queue("x_example", "create", response)
    args = arguments(tmp_path)
    args.command, args.model = "record-create-batch", "x_example"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"values": batch_create_values()})
    with pytest.raises(ValueError, match="batch create IDs"):
        schema.apply_plan(client, args, plan)
    assert len(rpc.mutations) == 1
    assert json.loads((tmp_path / "journal.json").read_text())["status"] == "requires_review"
    rpc.assert_complete()


def test_preview_is_read_only() -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    args = schema.SchemaArgs()
    args.command, args.model, args.name = "field-create", "res.partner", "x_reference"
    plan = schema.build_plan(
        schema.SchemaClient(*rpc.connection()),
        args,
        {"ttype": "char", "field_description": "Reference"},
    )
    assert plan["action"] == "create"
    assert not rpc.mutations
    rpc.assert_complete()


def computed_name_spec() -> RpcRecord:
    return {
        "compute": (
            "for record in self:\n"
            "    record['x_name'] = '%s - %s' % "
            "(record['x_date'], record['x_partner_id'].name)"
        ),
        "depends": "x_date,x_partner_id.name",
        "store": True,
        "readonly": True,
        "copied": False,
    }


def computed_name_field() -> RpcRecord:
    return {
        **partner_field(),
        "name": "x_name",
        "model": "x_document",
        "compute": False,
        "depends": False,
        "readonly": False,
        "copied": True,
        "store": True,
    }


def queue_computed_name_preview(rpc: ScriptedRpc, *, records: int = 0) -> None:
    rpc.queue("ir.model", "search_read", [{"id": 1, "model": "x_document", "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [computed_name_field()])
    rpc.queue("x_document", "fields_get", {"x_date": {"type": "date"}})
    rpc.queue(
        "x_document",
        "fields_get",
        {"x_partner_id": {"type": "many2one", "relation": "res.partner"}},
    )
    rpc.queue("res.partner", "fields_get", {"name": {"type": "char"}})
    rpc.queue("x_document", "search_count", records)


def test_computed_name_is_previewed_journaled_and_verified(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_computed_name_preview(rpc)
    queue_computed_name_preview(rpc)
    rpc.queue("ir.model.fields", "write", True)
    rpc.queue("ir.model.fields", "search_read", [{**computed_name_field(), **computed_name_spec()}])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", "x_document", "x_name"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, computed_name_spec())
    assert not rpc.mutations
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    assert len(rpc.mutations) == 1
    assert rpc.mutations[0].args == [[2], computed_name_spec()]
    assert all(
        call.kwargs == {"context": {"active_test": False}}
        for call in rpc.calls
        if call.method == "search_count"
    )
    rpc.assert_complete()


@pytest.mark.parametrize("stale", [False, True])
def test_computed_name_refuses_existing_records(tmp_path: Path, stale: bool) -> None:
    rpc = ScriptedRpc()
    queue_computed_name_preview(rpc, records=0 if stale else 1)
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", "x_document", "x_name"
    client = schema.SchemaClient(*rpc.connection())
    if stale:
        plan = schema.build_plan(client, args, computed_name_spec())
        queue_computed_name_preview(rpc, records=1)
        with pytest.raises(ValueError, match="populated"):
            schema.apply_plan(client, args, plan)
        assert (
            json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))["status"]
            == "requires_review"
        )
    else:
        with pytest.raises(ValueError, match="populated"):
            schema.build_plan(client, args, computed_name_spec())
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"required": True}, "must not be required inputs"),
        ({"readonly": False}, "readonly=true"),
        ({"copied": True}, "copied=false"),
        ({"compute": "for:"}, "invalid syntax"),
        ({"compute": "   "}, "nonempty"),
        ({"depends": "x_name"}, "themselves"),
        ({"depends": "x_date;import os"}, "field paths"),
    ],
)
def test_computed_name_rejects_unsafe_settings(
    tmp_path: Path, changes: RpcRecord, message: str
) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 1, "model": "x_document", "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [computed_name_field()])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", "x_document", "x_name"
    with pytest.raises((ValueError, SyntaxError), match=message):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()), args, {**computed_name_spec(), **changes}
        )
    assert not rpc.mutations
    rpc.assert_complete()


def test_computed_name_readback_mismatch_retains_review_journal(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_computed_name_preview(rpc)
    queue_computed_name_preview(rpc)
    rpc.queue("ir.model.fields", "write", True)
    rpc.queue(
        "ir.model.fields",
        "search_read",
        [{**computed_name_field(), **computed_name_spec(), "compute": "different"}],
    )
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", "x_document", "x_name"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, computed_name_spec())
    with pytest.raises(ValueError, match="compute"):
        schema.apply_plan(client, args, plan)
    assert (
        json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))["status"]
        == "requires_review"
    )
    assert len(rpc.mutations) == 1
    rpc.assert_complete()


@pytest.mark.parametrize(("model", "state"), [("res.partner", "base"), ("x_document", "base")])
def test_computed_name_refuses_nonmanual_models(tmp_path: Path, model: str, state: str) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 1, "model": model, "state": state}])
    rpc.queue("ir.model.fields", "search_read", [computed_name_field()])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", model, "x_name"
    with pytest.raises(ValueError, match="manual x_ model"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, computed_name_spec())
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("apply", [False, True])
def test_schema_cli_accepts_a_provider_without_bypassing_apply_guards(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], apply: bool
) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    if apply:
        queue_field_preview(rpc)
        rpc.queue("ir.model.fields", "create", 2)
        rpc.queue("ir.model.fields", "search_read", [partner_field()])
    options: dict[str, object] = {}

    def connect(**kwargs: object) -> RpcConnection:
        options.update(kwargs)
        return rpc.connection()

    path = tmp_path / "field.json"
    path.write_text(
        json.dumps({"ttype": "char", "field_description": "Reference"}), encoding="utf-8"
    )
    argv = [
        "--key-file",
        "explicit.key",
        "--target-url",
        "https://example.test",
        "--target-db",
        "example",
        "field-create",
        "res.partner",
        "x_reference",
        "--spec",
        str(path),
    ]
    if apply:
        with pytest.raises(SystemExit):
            schema.main([*argv, "--apply"], connection_provider=connect)
        assert not options
        argv += ["--apply", "--confirm-db", "example", "--journal", str(tmp_path / "journal.json")]
    schema.main(argv, connection_provider=connect)
    output = json.loads(capsys.readouterr().out)
    assert (output["status"] == "verified") if apply else (output["applied"] is False)
    assert options == {
        "key_file": Path("explicit.key"),
        "target_url": "https://example.test",
        "target_db": "example",
    }
    assert len(rpc.mutations) == (1 if apply else 0)
    rpc.assert_complete()


def test_field_creation_is_rechecked_journaled_and_verified(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    queue_field_preview(rpc)
    rpc.queue("ir.model.fields", "create", 2)
    rpc.queue("ir.model.fields", "search_read", [partner_field()])
    client = schema.SchemaClient(*rpc.connection())
    args = arguments(tmp_path, apply=True)
    plan = schema.build_plan(client, args, {"ttype": "char", "field_description": "Reference"})
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    path = tmp_path / "journal.json"
    assert json.loads(path.read_text(encoding="utf-8")) == journal
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert "test-key" not in path.read_text(encoding="utf-8")
    assert len(rpc.mutations) == 1
    rpc.assert_complete()


def one2many_spec() -> RpcRecord:
    return {
        "ttype": "one2many",
        "field_description": "Items",
        "relation": "x_example_item",
        "relation_field": "x_parent_id",
    }


def one2many_field() -> RpcRecord:
    return {
        "id": 2,
        "name": "x_item_ids",
        "model": "x_example_parent",
        "state": "manual",
        **one2many_spec(),
    }


def inverse_field() -> RpcRecord:
    return {
        "id": 3,
        "name": "x_parent_id",
        "model": "x_example_item",
        "ttype": "many2one",
        "relation": "x_example_parent",
        "store": True,
        "related": False,
        "compute": False,
    }


def queue_one2many_preview(
    rpc: ScriptedRpc, *, inverse: RpcRecord | None, existing: bool = False
) -> None:
    rpc.queue(
        "ir.model", "search_read", [{"id": 1, "model": "x_example_parent", "state": "manual"}]
    )
    rpc.queue("ir.model.fields", "search_read", [one2many_field()] if existing else [])
    rpc.queue("ir.model", "search_read", [{"id": 4}])
    rpc.queue("ir.model.fields", "search_read", [inverse] if inverse is not None else [])


@pytest.mark.parametrize("update", [False, True])
def test_one2many_is_previewed_journaled_and_verified(tmp_path: Path, update: bool) -> None:
    rpc = ScriptedRpc()
    queue_one2many_preview(rpc, inverse=inverse_field(), existing=update)
    queue_one2many_preview(rpc, inverse=inverse_field(), existing=update)
    rpc.queue("ir.model.fields", "write" if update else "create", True if update else 2)
    spec: RpcRecord = {"field_description": "Updated items"} if update else one2many_spec()
    rpc.queue("ir.model.fields", "search_read", [{**one2many_field(), **spec}])
    args = arguments(tmp_path)
    args.command = "field-update" if update else "field-create"
    args.model, args.name = "x_example_parent", "x_item_ids"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, spec)
    assert not rpc.mutations
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    expected = spec if update else {**spec, "name": args.name, "model_id": 1, "state": "manual"}
    assert rpc.mutations[0].args == ([[2], expected] if update else [expected])
    assert len(rpc.mutations) == 1
    rpc.assert_complete()


@pytest.mark.parametrize(
    "inverse",
    [
        None,
        {**inverse_field(), "ttype": "char"},
        {**inverse_field(), "relation": "res.partner"},
        {**inverse_field(), "store": False},
        {**inverse_field(), "related": "x_other_id.x_parent_id"},
        {**inverse_field(), "compute": "for record in self: pass"},
    ],
)
def test_one2many_rejects_invalid_inverse(tmp_path: Path, inverse: RpcRecord | None) -> None:
    rpc = ScriptedRpc()
    queue_one2many_preview(rpc, inverse=inverse)
    args = arguments(tmp_path)
    args.model, args.name = "x_example_parent", "x_item_ids"
    with pytest.raises(ValueError, match="one2many inverse"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, one2many_spec())
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("inverse_name", [None, "", 3, "x_parent_id.name"])
def test_one2many_requires_inverse_name(tmp_path: Path, inverse_name: object) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [])
    spec = one2many_spec()
    if inverse_name is None:
        del spec["relation_field"]
    else:
        spec["relation_field"] = inverse_name
    if inverse_name is None or isinstance(inverse_name, str):
        rpc.queue("ir.model", "search_read", [{"id": 4}])
    args = arguments(tmp_path)
    args.model, args.name = "x_example_parent", "x_item_ids"
    with pytest.raises(ValueError, match="relation_field"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, spec)
    assert not rpc.mutations
    rpc.assert_complete()


def test_one2many_inverse_cannot_change(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [one2many_field()])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", "x_example_parent", "x_item_ids"
    with pytest.raises(ValueError, match="inverse field requires an explicit migration"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()), args, {"relation_field": "x_other_id"}
        )
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("failure", ["stale_inverse", "readback"])
def test_one2many_failure_retains_review_journal(tmp_path: Path, failure: str) -> None:
    rpc = ScriptedRpc()
    queue_one2many_preview(rpc, inverse=inverse_field())
    queue_one2many_preview(
        rpc,
        inverse={**inverse_field(), "relation": "res.partner"}
        if failure == "stale_inverse"
        else inverse_field(),
    )
    if failure == "readback":
        rpc.queue("ir.model.fields", "create", 2)
        rpc.queue(
            "ir.model.fields", "search_read", [{**one2many_field(), "relation_field": "x_other_id"}]
        )
    args = arguments(tmp_path)
    args.model, args.name = "x_example_parent", "x_item_ids"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, one2many_spec())
    with pytest.raises(ValueError, match=r"one2many inverse|relation_field"):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == (1 if failure == "readback" else 0)
    rpc.assert_complete()


def test_relation_field_is_only_allowed_on_one2many(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    args = arguments(tmp_path)
    with pytest.raises(ValueError, match="relation_field requires one2many"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()),
            args,
            {"ttype": "char", "field_description": "Reference", "relation_field": "x_parent_id"},
        )
    assert not rpc.mutations
    rpc.assert_complete()


def test_many2one_deletion_refuses_dependent_one2many(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 4, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [{**inverse_field(), "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [one2many_field()])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-delete", "x_example_item", "x_parent_id"
    with pytest.raises(ValueError, match="dependent one2many"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    assert rpc.calls[-1].args[0] == [
        ["model", "=", "x_example_parent"],
        ["ttype", "=", "one2many"],
        ["relation", "=", "x_example_item"],
        ["relation_field", "=", "x_parent_id"],
    ]
    assert not rpc.mutations
    rpc.assert_complete()


def related_many2one_spec() -> RpcRecord:
    return {
        "ttype": "many2one",
        "field_description": "Owner",
        "relation": "res.partner",
        "related": "x_parent_id.x_owner_id",
        "readonly": True,
        "store": True,
        "copied": False,
        "required": False,
        "on_delete": "restrict",
    }


def related_many2one_field() -> RpcRecord:
    return {
        "id": 2,
        "name": "x_owner_id",
        "model": "x_example_item",
        "state": "manual",
        **related_many2one_spec(),
    }


def queue_related_many2one_preview(
    rpc: ScriptedRpc, *, existing: bool = False, target: RpcRecord | None = None
) -> None:
    rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [related_many2one_field()] if existing else [])
    rpc.queue(
        "x_example_item",
        "fields_get",
        {"x_parent_id": {"type": "many2one", "relation": "x_example_parent"}},
    )
    rpc.queue(
        "x_example_parent",
        "fields_get",
        {"x_owner_id": {"type": "many2one", "relation": "res.partner"}}
        if target is None
        else target,
    )
    if target is None:
        rpc.queue("ir.model", "search_read", [{"id": 4}])


@pytest.mark.parametrize("update", [False, True])
def test_related_many2one_is_previewed_journaled_and_verified(tmp_path: Path, update: bool) -> None:
    rpc = ScriptedRpc()
    queue_related_many2one_preview(rpc, existing=update)
    queue_related_many2one_preview(rpc, existing=update)
    rpc.queue("ir.model.fields", "write" if update else "create", True if update else 2)
    spec: RpcRecord = {"field_description": "Updated owner"} if update else related_many2one_spec()
    rpc.queue("ir.model.fields", "search_read", [{**related_many2one_field(), **spec}])
    args = arguments(tmp_path)
    args.command = "field-update" if update else "field-create"
    args.model, args.name = "x_example_item", "x_owner_id"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, spec)
    assert not rpc.mutations
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    expected = spec if update else {**spec, "name": args.name, "model_id": 1, "state": "manual"}
    assert rpc.mutations[0].args == ([[2], expected] if update else [expected])
    assert len(rpc.mutations) == 1
    rpc.assert_complete()


@pytest.mark.parametrize(
    "changes",
    [
        {"readonly": False},
        {"store": 0},
        {"copied": True},
        {"required": True},
    ],
)
def test_related_many2one_rejects_unsafe_settings(tmp_path: Path, changes: RpcRecord) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    with pytest.raises(ValueError, match="Related fields require"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()),
            arguments(tmp_path),
            {**related_many2one_spec(), **changes},
        )
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    "target",
    [
        {},
        {"x_owner_id": {"type": "char"}},
        {"x_owner_id": {"type": "many2one", "relation": "res.users"}},
    ],
)
def test_related_many2one_rejects_incompatible_targets(tmp_path: Path, target: RpcRecord) -> None:
    rpc = ScriptedRpc()
    queue_related_many2one_preview(rpc, target=target)
    args = arguments(tmp_path)
    args.model, args.name = "x_example_item", "x_owner_id"
    with pytest.raises(ValueError, match=r"related field|Related target"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, related_many2one_spec())
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    "changes",
    [
        {"related": "x_other_id.x_owner_id"},
        {"store": False},
        {"relation": "res.users"},
    ],
)
def test_related_many2one_refuses_migrations(tmp_path: Path, changes: RpcRecord) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [related_many2one_field()])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-update", "x_example_item", "x_owner_id"
    with pytest.raises(ValueError, match="explicit migration"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, changes)
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("failure", ["stale_target", "readback"])
def test_related_many2one_failure_retains_review_journal(tmp_path: Path, failure: str) -> None:
    rpc = ScriptedRpc()
    queue_related_many2one_preview(rpc)
    queue_related_many2one_preview(
        rpc,
        target={"x_owner_id": {"type": "many2one", "relation": "res.users"}}
        if failure == "stale_target"
        else None,
    )
    if failure == "readback":
        rpc.queue("ir.model.fields", "create", 2)
        rpc.queue(
            "ir.model.fields",
            "search_read",
            [{**related_many2one_field(), "related": "x_parent_id.x_other_id"}],
        )
    args = arguments(tmp_path)
    args.model, args.name = "x_example_item", "x_owner_id"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, related_many2one_spec())
    with pytest.raises(ValueError, match=r"Related target model|Saved setting mismatch: related"):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == (1 if failure == "readback" else 0)
    rpc.assert_complete()


def currency_field() -> RpcRecord:
    return {
        "id": 5,
        "name": "x_currency_id",
        "model": "x_example_item",
        "state": "manual",
        "ttype": "many2one",
        "relation": "res.currency",
    }


@pytest.mark.parametrize(
    "kind",
    [
        "boolean",
        "char",
        "text",
        "html",
        "integer",
        "float",
        "monetary",
        "date",
        "datetime",
        "binary",
        "selection",
        "many2one",
        "one2many",
        "many2many",
    ],
)
@pytest.mark.parametrize("stored", [False, True])
def test_related_field_types_inherit_target_metadata(kind: str, stored: bool) -> None:
    rpc = ScriptedRpc()
    spec: RpcRecord = {
        "ttype": kind,
        "field_description": "Related value",
        "related": "x_parent_id.x_source",
        "readonly": True,
        "store": stored,
        "copied": False,
        "required": False,
    }
    target: RpcRecord = {"type": kind}
    if kind in {"many2one", "one2many", "many2many"}:
        spec["relation"] = target["relation"] = "res.partner"
    if kind == "one2many":
        spec["relation_field"] = target["relation_field"] = "parent_id"
    if kind == "monetary":
        spec["currency_field"] = "x_currency_id"
    if kind == "many2many" and stored:
        spec.update(
            {
                "relation_table": "x_example_related_partner_rel",
                "column1": "item_id",
                "column2": "partner_id",
            }
        )
    rpc.queue(
        "x_example_item",
        "fields_get",
        {"x_parent_id": {"type": "many2one", "relation": "x_example_parent"}},
    )
    rpc.queue("x_example_parent", "fields_get", {"x_source": target})
    if kind in {"many2one", "one2many", "many2many"}:
        rpc.queue("ir.model", "search_read", [{"id": 4}])
    if kind == "monetary":
        rpc.queue("ir.model.fields", "search_read", [currency_field()])
    if kind == "many2many" and stored:
        rpc.queue("ir.model.fields", "search_read", [])
    values = schema.field_values(
        schema.SchemaClient(*rpc.connection()),
        spec,
        None,
        "x_example_item",
    )
    assert values == spec
    assert "selection_ids" not in values
    assert not rpc.mutations
    rpc.assert_complete()


def test_related_field_can_alias_one_field_without_traversal() -> None:
    rpc = ScriptedRpc()
    rpc.queue("res.partner", "fields_get", {"name": {"type": "char"}})
    spec: RpcRecord = {
        "ttype": "char",
        "field_description": "Alias",
        "related": "name",
        "readonly": True,
        "store": False,
        "copied": False,
        "required": False,
    }
    assert (
        schema.field_values(
            schema.SchemaClient(*rpc.connection()),
            spec,
            None,
            "res.partner",
        )
        == spec
    )
    rpc.assert_complete()


@pytest.mark.parametrize("kind", ["one2many", "many2many"])
def test_related_paths_cannot_traverse_collections(kind: str) -> None:
    rpc = ScriptedRpc()
    rpc.queue(
        "x_example_item",
        "fields_get",
        {"x_parent_id": {"type": kind, "relation": "x_example_parent"}},
    )
    with pytest.raises(ValueError, match="only Many2one"):
        schema.field_values(
            schema.SchemaClient(*rpc.connection()),
            related_many2one_spec(),
            None,
            "x_example_item",
        )
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("kind", ["selection", "one2many", "many2many"])
def test_related_metadata_overrides_are_refused(kind: str) -> None:
    rpc = ScriptedRpc()
    spec: RpcRecord = {
        "ttype": kind,
        "field_description": "Alias",
        "related": "x_source",
        "readonly": True,
        "store": False,
        "copied": False,
        "required": False,
    }
    target: RpcRecord = {"type": kind}
    if kind in {"one2many", "many2many"}:
        spec["relation"] = target["relation"] = "res.partner"
    if kind == "one2many":
        spec["relation_field"] = "wrong_id"
        target["relation_field"] = "parent_id"
    elif kind == "many2many":
        spec["relation_table"] = "x_unwanted_table"
    else:
        spec["selection"] = [["wrong", "Wrong"]]
    rpc.queue("x_example_item", "fields_get", {"x_source": target})
    if kind in {"one2many", "many2many"}:
        rpc.queue("ir.model", "search_read", [{"id": 4}])
    with pytest.raises(
        ValueError, match=r"inverse must match|stored many2many|non-related selection"
    ):
        schema.field_values(schema.SchemaClient(*rpc.connection()), spec, None, "x_example_item")
    assert not rpc.mutations
    rpc.assert_complete()


def monetary_spec() -> RpcRecord:
    return {
        "ttype": "monetary",
        "field_description": "Amount",
        "currency_field": "x_currency_id",
    }


def monetary_field() -> RpcRecord:
    return {
        "id": 2,
        "model": "x_example_item",
        "name": "x_amount",
        "state": "manual",
        **monetary_spec(),
    }


def queue_monetary_preview(
    rpc: ScriptedRpc,
    *,
    existing: bool = False,
    currency: RpcRecord | None = None,
) -> None:
    rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [monetary_field()] if existing else [])
    rpc.queue(
        "ir.model.fields", "search_read", [currency_field() if currency is None else currency]
    )


@pytest.mark.parametrize("update", [False, True])
def test_monetary_currency_binding_is_journaled_and_verified(tmp_path: Path, update: bool) -> None:
    rpc = ScriptedRpc()
    queue_monetary_preview(rpc, existing=update)
    queue_monetary_preview(rpc, existing=update)
    rpc.queue("ir.model.fields", "write" if update else "create", True if update else 2)
    spec: RpcRecord = {"field_description": "Updated amount"} if update else monetary_spec()
    rpc.queue("ir.model.fields", "search_read", [{**monetary_field(), **spec}])
    args = arguments(tmp_path)
    args.command = "field-update" if update else "field-create"
    args.model, args.name = "x_example_item", "x_amount"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, spec)
    assert not rpc.mutations
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    assert len(rpc.mutations) == 1
    rpc.assert_complete()


@pytest.mark.parametrize(
    "currency",
    [None, {**currency_field(), "ttype": "char"}, {**currency_field(), "relation": "res.partner"}],
)
def test_monetary_requires_existing_currency_relation(currency: RpcRecord | None) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model.fields", "search_read", [] if currency is None else [currency])
    with pytest.raises(ValueError, match=r"existing many2one to res\.currency"):
        schema.field_values(
            schema.SchemaClient(*rpc.connection()), monetary_spec(), None, "x_example_item"
        )
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("name", [None, "", 5, "x_company_id.currency_id"])
def test_monetary_requires_explicit_local_currency_field(name: object) -> None:
    rpc = ScriptedRpc()
    spec = monetary_spec()
    if name is None:
        del spec["currency_field"]
    else:
        spec["currency_field"] = name
    with pytest.raises(ValueError, match="currency_field"):
        schema.field_values(schema.SchemaClient(*rpc.connection()), spec, None, "x_example_item")
    assert not rpc.calls


def test_monetary_currency_binding_cannot_change() -> None:
    rpc = ScriptedRpc()
    with pytest.raises(ValueError, match="currency field requires an explicit migration"):
        schema.field_values(
            schema.SchemaClient(*rpc.connection()),
            {"currency_field": "other_currency_id"},
            monetary_field(),
            "x_example_item",
        )
    assert not rpc.calls


@pytest.mark.parametrize("failure", ["stale_currency", "readback"])
def test_monetary_failures_retain_review_journal(tmp_path: Path, failure: str) -> None:
    rpc = ScriptedRpc()
    queue_monetary_preview(rpc)
    queue_monetary_preview(
        rpc,
        currency={**currency_field(), "relation": "res.partner"}
        if failure == "stale_currency"
        else None,
    )
    if failure == "readback":
        rpc.queue("ir.model.fields", "create", 2)
        rpc.queue(
            "ir.model.fields", "search_read", [{**monetary_field(), "currency_field": "other_id"}]
        )
    args = arguments(tmp_path)
    args.model, args.name = "x_example_item", "x_amount"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, monetary_spec())
    with pytest.raises(ValueError, match=r"currency_field"):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == (1 if failure == "readback" else 0)
    rpc.assert_complete()


def test_currency_field_cannot_be_deleted_while_monetary_fields_use_it(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])
    rpc.queue("ir.model.fields", "search_read", [currency_field()])
    rpc.queue("ir.model.fields", "search_read", [monetary_field()])
    args = arguments(tmp_path)
    args.command, args.model, args.name = "field-delete", "x_example_item", "x_currency_id"
    with pytest.raises(ValueError, match="dependent monetary fields"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("command", ["record-create", "record-set", "record-set-batch"])
@pytest.mark.parametrize("amount", [0, -12.34, 123.45])
def test_monetary_record_writes_preserve_amounts(
    tmp_path: Path,
    command: str,
    amount: int | float,
) -> None:
    rpc = ScriptedRpc()
    fields = {
        "x_amount": {"type": "monetary", "currency_field": "x_currency_id", "store": True},
        "x_currency_id": {"type": "many2one", "relation": "res.currency", "store": True},
    }
    values = {"x_amount": amount, "x_currency_id": 7}
    before = [{"id": 10, "x_amount": 1.0, "x_currency_id": [7, "Example currency"]}]
    if command == "record-set-batch":
        before.append({**before[0], "id": 11})
    args = arguments(tmp_path)
    args.command, args.model, args.record_id = command, "x_example_item", 10
    args.record_ids = [10, 11]
    for _ in range(2):
        rpc.queue(args.model, "fields_get", fields)
        rpc.queue("res.currency", "search_read", [{"id": 7}])
        if command != "record-create":
            rpc.queue(args.model, "search_read", before)
        rpc.queue("ir.module.module", "search_read", [])
    rpc.queue(
        args.model,
        "create" if command == "record-create" else "write",
        10 if command == "record-create" else True,
    )
    rpc.queue(
        args.model,
        "search_read",
        [{**row, **values, "x_currency_id": [7, "Example currency"]} for row in before],
    )
    client = schema.SchemaClient(*rpc.connection())
    spec: RpcRecord = {"values": values}
    if command != "record-create":
        spec["expected"] = {"x_amount": 1.0}
    plan = schema.build_plan(client, args, spec)
    assert not rpc.mutations
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    assert rpc.mutations[0].args[-1] == values
    rpc.assert_complete()


@pytest.mark.parametrize("value", [False, True, None, "12.34", float("inf"), float("nan")])
def test_invalid_monetary_amounts_are_refused(value: object) -> None:
    with pytest.raises(ValueError):
        schema.record_value({"type": "monetary"}, value)


def test_monetary_readback_rounding_is_not_silently_accepted(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    for _ in range(2):
        rpc.queue(
            "x_example_item",
            "fields_get",
            {"x_amount": {"type": "monetary", "currency_field": "x_currency_id"}},
        )
        rpc.queue("ir.module.module", "search_read", [])
    rpc.queue("x_example_item", "create", 10)
    rpc.queue("x_example_item", "search_read", [{"id": 10, "x_amount": 1.24}])
    args = arguments(tmp_path)
    args.command, args.model = "record-create", "x_example_item"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"values": {"x_amount": 1.235}})
    with pytest.raises(ValueError, match="Saved field value mismatch"):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == 1
    rpc.assert_complete()


@pytest.mark.parametrize("failure", ["stale", "lost_response", "readback"])
def test_failed_schema_writes_retain_review_journal(tmp_path: Path, failure: str) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    queue_field_preview(rpc, existing=failure == "stale")
    if failure != "stale":
        rpc.queue(
            "ir.model.fields",
            "create",
            RuntimeError("Unknown mutation outcome") if failure == "lost_response" else 2,
        )
    if failure == "readback":
        rpc.queue("ir.model.fields", "search_read", [{**partner_field(), "ttype": "text"}])
    client = schema.SchemaClient(*rpc.connection())
    args = arguments(tmp_path)
    plan = schema.build_plan(client, args, {"ttype": "char", "field_description": "Reference"})
    with pytest.raises((ValueError, RuntimeError)):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == (0 if failure == "stale" else 1)
    rpc.assert_complete()


def test_existing_journal_refuses_mutation(tmp_path: Path) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc)
    client = schema.SchemaClient(*rpc.connection())
    args = arguments(tmp_path)
    plan = schema.build_plan(client, args, {"ttype": "char", "field_description": "Reference"})
    path = tmp_path / "journal.json"
    path.write_text("original", encoding="utf-8")
    with pytest.raises(FileExistsError):
        schema.apply_plan(client, args, plan)
    assert path.read_text(encoding="utf-8") == "original"
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("noop", [False, True])
def test_record_updates_and_noops_keep_expected_value_guards(tmp_path: Path, noop: bool) -> None:
    rpc = ScriptedRpc()
    metadata = {
        "name": {"type": "char", "store": True},
        "write_date": {"type": "datetime"},
    }
    original = {"id": 9, "name": "Before", "write_date": "2026-01-01 00:00:00"}
    for _ in range(2):
        rpc.queue("res.partner", "fields_get", metadata)
        rpc.queue("res.partner", "search_read", [original])
        rpc.queue("ir.module.module", "search_read", [])
    desired = "Before" if noop else "After"
    if not noop:
        rpc.queue("res.partner", "write", True)
    rpc.queue("res.partner", "search_read", [{**original, "name": desired}])
    args = arguments(tmp_path)
    args.command, args.record_id = "record-set", 9
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(
        client, args, {"values": {"name": desired}, "expected": {"name": "Before"}}
    )
    journal = schema.apply_plan(client, args, plan)
    assert journal["status"] == "verified"
    assert bool(journal.get("no_change")) == noop
    assert len(rpc.mutations) == (0 if noop else 1)
    rpc.assert_complete()


def primary_attachment() -> RpcRecord:
    return {
        "id": 42,
        "name": "proof.pdf",
        "type": "binary",
        "res_model": "res.partner",
        "res_id": 9,
        "res_field": False,
        "public": False,
        "checksum": "synthetic-checksum",
        "file_size": 100,
    }


def queue_primary_attachment_preview(
    rpc: ScriptedRpc,
    *,
    before: object = False,
    attachment: RpcRecord | None = None,
    stop_after_attachment: bool = False,
) -> None:
    rpc.queue(
        "res.partner",
        "fields_get",
        {
            "message_main_attachment_id": {
                "type": "many2one",
                "relation": "ir.attachment",
                "store": True,
                "readonly": False,
            },
            "write_date": {"type": "datetime"},
            "message_ids": {"type": "one2many"},
        },
    )
    rpc.queue(
        "ir.attachment", "search_read", [primary_attachment() if attachment is None else attachment]
    )
    if stop_after_attachment:
        return
    rpc.queue(
        "res.partner",
        "search_read",
        [
            {
                "id": 9,
                "message_main_attachment_id": before,
                "write_date": "2026-01-01 00:00:00",
            }
        ],
    )
    rpc.queue("ir.module.module", "search_read", [])


@pytest.mark.parametrize(("apply", "noop"), [(False, False), (True, False), (True, True)])
def test_primary_attachment_is_guarded_journaled_and_verified(
    tmp_path: Path,
    apply: bool,
    noop: bool,
) -> None:
    rpc = ScriptedRpc()
    before: object = [42, "proof.pdf"] if noop else False
    queue_primary_attachment_preview(rpc, before=before)
    if apply:
        queue_primary_attachment_preview(rpc, before=before)
        queue_attachment_audit(rpc)
        if not noop:
            rpc.queue("res.partner", "write", True)
        rpc.queue(
            "res.partner",
            "search_read",
            [
                {
                    "id": 9,
                    "message_main_attachment_id": [42, "proof.pdf"],
                    "write_date": "2026-01-01 00:00:00",
                }
            ],
        )
        rpc.queue("ir.attachment", "search_read", [primary_attachment()])
        queue_attachment_audit(rpc)
    args = arguments(tmp_path)
    args.command, args.record_id = "record-set", 9
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(
        client,
        args,
        {
            "values": {"message_main_attachment_id": 42},
            "expected": {"message_main_attachment_id": 42 if noop else False},
        },
    )
    assert not rpc.mutations
    assert plan["kind"] == "record"
    assert plan.get("primary_attachment") == primary_attachment()
    if apply:
        journal = schema.apply_plan(client, args, plan)
        assert journal["status"] == "verified"
        assert bool(journal.get("no_change")) == noop
        assert len(rpc.mutations) == (0 if noop else 1)
        if not noop:
            assert rpc.mutations[0].args == [[9], {"message_main_attachment_id": 42}]
            assert rpc.mutations[0].kwargs["context"] == {**schema.QUIET_CONTEXT, "lang": "en_US"}
        assert json.loads((tmp_path / "journal.json").read_text(encoding="utf-8")) == journal
    rpc.assert_complete()


@pytest.mark.parametrize(
    "changes",
    [
        {"res_model": "account.move"},
        {"res_id": 10},
        {"public": True},
        {"res_field": "image_1920"},
        {"type": "url"},
    ],
)
def test_primary_attachment_refuses_nonprivate_or_foreign_documents(
    tmp_path: Path,
    changes: RpcRecord,
) -> None:
    rpc = ScriptedRpc()
    queue_primary_attachment_preview(
        rpc,
        attachment={**primary_attachment(), **changes},
        stop_after_attachment=True,
    )
    args = arguments(tmp_path)
    args.command, args.record_id = "record-set", 9
    with pytest.raises(ValueError, match="private binary attachment owned by"):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()),
            args,
            {
                "values": {"message_main_attachment_id": 42},
                "expected": {"message_main_attachment_id": False},
            },
        )
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    "failure", ["owner", "checksum", "readback", "attachment_readback", "chatter"]
)
def test_primary_attachment_failures_retain_review_journals_without_retry(
    tmp_path: Path,
    failure: str,
) -> None:
    rpc = ScriptedRpc()
    queue_primary_attachment_preview(rpc)
    changed = primary_attachment()
    if failure == "owner":
        changed["res_id"] = 10
    elif failure == "checksum":
        changed["checksum"] = "changed-checksum"
    queue_primary_attachment_preview(
        rpc,
        attachment=changed,
        stop_after_attachment=failure == "owner",
    )
    if failure in {"readback", "attachment_readback", "chatter"}:
        queue_attachment_audit(rpc)
        rpc.queue("res.partner", "write", True)
        rpc.queue(
            "res.partner",
            "search_read",
            [
                {
                    "id": 9,
                    "message_main_attachment_id": False
                    if failure == "readback"
                    else [42, "proof.pdf"],
                    "write_date": "2026-01-01 00:00:00",
                }
            ],
        )
        if failure != "readback":
            rpc.queue(
                "ir.attachment",
                "search_read",
                [
                    {**primary_attachment(), "public": True}
                    if failure == "attachment_readback"
                    else primary_attachment()
                ],
            )
        if failure == "chatter":
            queue_attachment_audit(rpc, changed=True)
    args = arguments(tmp_path)
    args.command, args.record_id = "record-set", 9
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(
        client,
        args,
        {
            "values": {"message_main_attachment_id": 42},
            "expected": {"message_main_attachment_id": False},
        },
    )
    with pytest.raises(ValueError):
        schema.apply_plan(client, args, plan)
    assert (
        json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))["status"]
        == "requires_review"
    )
    assert len(rpc.mutations) == (
        1 if failure in {"readback", "attachment_readback", "chatter"} else 0
    )
    rpc.assert_complete()


@pytest.mark.parametrize("failure", ["no_guard", "create", "batch", "clear", "wrong_relation"])
def test_primary_attachment_requires_single_existing_target_and_explicit_guard(
    tmp_path: Path,
    failure: str,
) -> None:
    rpc = ScriptedRpc()
    rpc.queue(
        "res.partner",
        "fields_get",
        {
            "message_main_attachment_id": {
                "type": "many2one",
                "relation": "res.partner" if failure == "wrong_relation" else "ir.attachment",
            },
        },
    )
    args = arguments(tmp_path)
    args.command = (
        "record-create"
        if failure == "create"
        else "record-set-batch"
        if failure == "batch"
        else "record-set"
    )
    args.record_id, args.record_ids = 9, [9]
    spec: RpcRecord = {
        "values": {"message_main_attachment_id": False if failure == "clear" else 42}
    }
    if failure not in {"create", "no_guard"}:
        spec["expected"] = {"message_main_attachment_id": False}
    with pytest.raises(ValueError, match="Primary attachment"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, spec)
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("failure", [None, "missing", "stale", "readback"])
def test_reference_records_validate_targets_recheck_and_verify(
    tmp_path: Path, failure: str | None
) -> None:
    rpc = ScriptedRpc()
    metadata = {
        "action": {
            "type": "reference",
            "selection": [["ir.actions.act_window", "Window Action"]],
        }
    }
    for attempt in range(1 if failure == "missing" else 2):
        rpc.queue("ir.ui.menu", "fields_get", metadata)
        missing = failure == "missing" or (failure == "stale" and attempt == 1)
        rpc.queue("ir.actions.act_window", "search_read", [] if missing else [{"id": 7}])
        if not missing:
            rpc.queue("ir.module.module", "search_read", [])
    values = {"action": "ir.actions.act_window,7"}
    if failure in {None, "readback"}:
        rpc.queue("ir.ui.menu", "create", 42)
        rpc.queue(
            "ir.ui.menu",
            "search_read",
            [{"id": 42, "action": False if failure == "readback" else values["action"]}],
        )
    args = arguments(tmp_path)
    args.command, args.model = "record-create", "ir.ui.menu"
    client = schema.SchemaClient(*rpc.connection())
    if failure == "missing":
        with pytest.raises(ValueError, match="referenced record"):
            schema.build_plan(client, args, {"values": values})
    else:
        plan = schema.build_plan(client, args, {"values": values})
        if failure:
            with pytest.raises(ValueError, match=r"referenced record|Saved field value mismatch"):
                schema.apply_plan(client, args, plan)
        else:
            assert schema.apply_plan(client, args, plan)["status"] == "verified"
            assert rpc.mutations[0].args == [values]
        journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
        assert journal["status"] == ("verified" if failure is None else "requires_review")
    assert len(rpc.mutations) == (1 if failure in {None, "readback"} else 0)
    rpc.assert_complete()


@pytest.mark.parametrize(
    "value",
    [
        None,
        7,
        True,
        "",
        "ir.actions.act_window,0",
        "ir.actions.act_window,01",
        "ir.actions.act_window,-7",
        "ir.actions.act_window,7,8",
        "res.partner,7",
        "ir.actions.act_window,7.0",
        "ir.actions.act_window, 7",
    ],
)
def test_reference_values_refuse_malformed_or_unlisted_targets(value: object) -> None:
    field: RpcRecord = {
        "type": "reference",
        "selection": [["ir.actions.act_window", "Window Action"]],
    }
    with pytest.raises(ValueError, match=r"References must|Unknown reference model"):
        schema.record_value(field, value)
    assert schema.record_value(field, False) is False


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("chatter", ["quiet", "normal"])
def test_record_create_cli_previews_or_creates_with_context_and_readback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], apply: bool, chatter: str
) -> None:
    rpc = ScriptedRpc()
    metadata = {
        "name": {"type": "char", "required": True, "store": True},
        "parent_id": {"type": "many2one", "relation": "res.partner"},
        "comment": {"type": "text"},
        "properties": {"type": "json"},
        "write_date": {"type": "datetime"},
        "message_ids": {"type": "one2many"},
    }
    values = {"name": "New", "parent_id": 7, "comment": False, "properties": {"key": "value"}}
    for _ in range(2 if apply else 1):
        rpc.queue("res.lang", "search_read", [{"id": 3}])
        rpc.queue("res.partner", "fields_get", metadata)
        rpc.queue("res.partner", "search_read", [{"id": 7}])
        if chatter == "quiet":
            rpc.queue("ir.module.module", "search_read", [])
    if apply:
        rpc.queue("res.partner", "create", 42)
        rpc.queue(
            "res.partner",
            "search_read",
            [{**values, "id": 42, "parent_id": [7, "Parent"], "write_date": "2026-01-01 00:00:00"}],
        )
        if chatter == "quiet":
            rpc.queue("mail.message", "search_read", [])
            rpc.queue("mail.mail", "search_read", [])
    spec_path, journal_path = tmp_path / "spec.json", tmp_path / "journal.json"
    spec_path.write_text(json.dumps({"values": values}), encoding="utf-8")
    argv = [
        "--target-url",
        "https://example.test",
        "--target-db",
        "example",
        "record-create",
        "res.partner",
        "--spec",
        str(spec_path),
        "--chatter",
        chatter,
        "--lang",
        "fr_FR",
    ]
    if apply:
        for options in (
            ["--apply"],
            ["--apply", "--confirm-db", "wrong", "--journal", str(journal_path)],
        ):
            with pytest.raises(SystemExit):
                schema.main([*argv, *options], connection_provider=rpc.connection)
            assert not rpc.calls
        argv += ["--apply", "--confirm-db", "example", "--journal", str(journal_path)]
    schema.main(argv, connection_provider=rpc.connection)
    output = json.loads(capsys.readouterr().out)
    if apply:
        assert output["status"] == "verified"
        assert output["result"] == output["after"]["id"] == 42
        assert output["plan"]["before"] is None
        assert json.loads(journal_path.read_text(encoding="utf-8")) == output
        if os.name == "posix":
            assert journal_path.stat().st_mode & 0o777 == 0o600
        assert len(rpc.mutations) == 1
        mutation = rpc.mutations[0]
        assert mutation.args == [values]
        assert mutation.kwargs["context"] == (
            {**schema.QUIET_CONTEXT, "lang": "fr_FR"}
            if chatter == "quiet"
            else {"active_test": False, "lang": "fr_FR"}
        )
        readback = next(
            call
            for call in rpc.calls
            if call.model == "res.partner"
            and call.method == "search_read"
            and call.args == [[["id", "in", [42]]]]
        )
        assert readback.kwargs["fields"] == [
            "id",
            "comment",
            "name",
            "parent_id",
            "properties",
            "write_date",
        ]
        if chatter == "quiet":
            assert (
                output["chatter_before"]
                == output["chatter_after"]
                == {"mail.message": [], "mail.mail": []}
            )
            audits = [call for call in rpc.calls if call.model in {"mail.message", "mail.mail"}]
            assert all(
                call.args == [[["model", "=", "res.partner"], ["res_id", "in", [42]]]]
                for call in audits
            )
    else:
        assert output["applied"] is False
        assert output["action"] == "create"
        assert output["before"] is None
        assert output["values"] == values
        assert not rpc.mutations
        assert not journal_path.exists()
    rpc.assert_complete()


@pytest.mark.parametrize(
    ("spec", "field", "message"),
    [
        ({"values": {"name": "New"}, "expected": {}}, None, "supports only values"),
        ({"values": {}}, None, "nonempty object"),
        ({"values": {"name": "New"}}, {}, "Unknown or inaccessible"),
        ({"values": {"name": "New"}}, {"readonly": True}, "readonly"),
        ({"values": {"name": "New"}}, {"store": False}, "non-stored"),
        ({"values": {"name": "New"}}, {"related": "parent_id.name"}, "related"),
        ({"values": {"name": [7]}}, {"type": "many2many"}, "Unsupported record field type"),
        ({"values": {"name": False}}, {"required": True}, "required field"),
    ],
)
def test_record_create_reuses_field_safety_and_rejects_expected_guards(
    tmp_path: Path, spec: RpcRecord, field: RpcRecord | None, message: str
) -> None:
    rpc = ScriptedRpc()
    if field is not None:
        rpc.queue("res.partner", "fields_get", {"name": {"type": "char", **field}} if field else {})
    args = arguments(tmp_path)
    args.command = "record-create"
    with pytest.raises(ValueError, match=message):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, spec)
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("acknowledged", [False, True])
def test_record_create_requires_automation_acknowledgement(
    tmp_path: Path, acknowledged: bool
) -> None:
    rpc = ScriptedRpc()
    rpc.queue("res.partner", "fields_get", {"name": {"type": "char"}})
    rpc.queue("ir.module.module", "search_read", [{"id": 1}])
    args = arguments(tmp_path)
    args.command, args.allow_automation = "record-create", acknowledged
    client = schema.SchemaClient(*rpc.connection())
    if acknowledged:
        assert schema.build_plan(client, args, {"values": {"name": "New"}})["action"] == "create"
    else:
        with pytest.raises(ValueError, match="Automation is installed"):
            schema.build_plan(client, args, {"values": {"name": "New"}})
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    "failure",
    ["existing_journal", "stale", "lost_response", "invalid_response", "readback", "chatter"],
)
def test_record_create_failures_never_retry_or_delete(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    rpc = ScriptedRpc()
    metadata = {"name": {"type": "char"}, "message_ids": {"type": "one2many"}}
    rpc.queue("res.partner", "fields_get", metadata)
    rpc.queue("ir.module.module", "search_read", [])
    args = arguments(tmp_path)
    args.command = "record-create"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, {"values": {"name": "New"}})
    path = tmp_path / "journal.json"
    if failure == "existing_journal":
        path.write_text("original", encoding="utf-8")
        with pytest.raises(FileExistsError):
            schema.apply_plan(client, args, plan)
        assert path.read_text(encoding="utf-8") == "original"
        assert not rpc.mutations
        rpc.assert_complete()
        return
    rpc.queue(
        "res.partner",
        "fields_get",
        {**metadata, "name": {"type": "char", "required": True}}
        if failure == "stale"
        else metadata,
    )
    rpc.queue("ir.module.module", "search_read", [])
    if failure != "stale":
        rpc.queue(
            "res.partner",
            "create",
            RuntimeError("Unknown mutation outcome: synthetic-private-value")
            if failure == "lost_response"
            else True
            if failure == "invalid_response"
            else 42,
        )
    if failure in {"readback", "chatter"}:
        rpc.queue(
            "res.partner",
            "search_read",
            [{"id": 42, "name": "Wrong" if failure == "readback" else "New"}],
        )
    if failure == "chatter":
        rpc.queue("mail.message", "search_read", [{"id": 8}])
        rpc.queue("mail.mail", "search_read", [])
    with pytest.raises((ValueError, RuntimeError)) as caught:
        schema.apply_plan(client, args, plan)
    journal = json.loads(path.read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    if failure in {"readback", "chatter"}:
        assert journal["result"] == 42
    if failure == "lost_response":
        assert "synthetic-private-value" in str(caught.value)
        assert "synthetic-private-value" not in caplog.text
        assert any("error_type=RuntimeError" in record.message for record in caplog.records)
        assert all(record.exc_info is None for record in caplog.records)
    assert [call.method for call in rpc.mutations] == ([] if failure == "stale" else ["create"])
    rpc.assert_complete()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ({"type": "many2one"}, True),
        ({"type": "many2one"}, 0),
        ({"type": "integer"}, False),
        ({"type": "float"}, float("nan")),
        ({"type": "char", "required": True}, False),
        ({"type": "date"}, "2026-13-01"),
        ({"type": "json"}, {"invalid": float("inf")}),
    ],
)
def test_invalid_record_values_fail(field: RpcRecord, value: object) -> None:
    with pytest.raises(ValueError):
        schema.record_value(field, value)


@pytest.mark.parametrize(
    "options",
    [
        ["--apply"],
        ["--apply", "--confirm-db", "wrong", "--journal", "journal.json"],
        ["--apply", "--confirm-db", "example", "--journal", "journal.json"],
    ],
)
def test_delete_confirmation_and_data_loss_gates(options: list[str]) -> None:
    with pytest.raises(SystemExit):
        schema.parse_args(
            [
                "--target-url",
                "https://example.test",
                "--target-db",
                "example",
                "field-delete",
                "res.partner",
                "x_reference",
                *options,
            ]
        )


def test_batch_record_ids_are_isolated_between_argument_instances() -> None:
    first, second = schema.SchemaArgs(), schema.SchemaArgs()
    first.record_ids.append(1)
    assert second.record_ids == []


def manual_kanban() -> RpcRecord:
    return {
        "id": 12,
        "name": "example.kanban",
        "model": "x_example",
        "inherit_id": False,
        "mode": "primary",
        "type": "kanban",
        "arch_db": '<kanban><templates><t t-name="card"><field name="x_old"/></t></templates></kanban>',
        "active": True,
        "priority": 16,
    }


def queue_manual_view(
    rpc: ScriptedRpc,
    *,
    registered: str | None = None,
    opt_in: bool = True,
    before: RpcRecord | None = None,
) -> None:
    rpc.queue("ir.model", "search_read", [{"id": 1, "model": "x_example", "state": "manual"}])
    rpc.queue("ir.ui.view", "search_read", [before or manual_kanban()])
    rpc.queue("ir.model.data", "search_read", [{"module": "custom_export", "name": "example_view"}])
    if opt_in:
        rpc.queue(
            "ir.module.module",
            "search_read",
            [] if registered is None else [{"name": "custom_export", "state": registered}],
        )
    if opt_in and registered is None:
        rpc.queue("ir.model", "search_read", [{"id": 1, "state": "manual"}])


@pytest.mark.parametrize("registered", [None, "installed", "uninstalled"])
@pytest.mark.parametrize("opt_in", [False, True])
def test_unregistered_manual_view_namespace_requires_opt_in_and_no_module(
    registered: str | None,
    opt_in: bool,
) -> None:
    rpc = ScriptedRpc()
    queue_manual_view(rpc, registered=registered, opt_in=opt_in)
    args = schema.SchemaArgs()
    args.command, args.model, args.name = "view-update", "x_example", "example.kanban"
    args.allow_unregistered_view_namespace = opt_in
    spec: RpcRecord = {
        "arch_db": '<kanban><templates><t t-name="card"><field name="x_new"/></t></templates></kanban>'
    }
    if opt_in and registered is None:
        plan = schema.build_plan(schema.SchemaClient(*rpc.connection()), args, spec)
        assert plan["action"] == "update"
        assert plan["values"]["arch_db"] == spec["arch_db"]
    else:
        with pytest.raises(ValueError, match=r"module-owned|registered modules"):
            schema.build_plan(schema.SchemaClient(*rpc.connection()), args, spec)
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("registered_at_apply", [False, True])
def test_manual_kanban_update_rechecks_namespace_and_verifies(
    tmp_path: Path,
    registered_at_apply: bool,
) -> None:
    rpc = ScriptedRpc()
    args = arguments(tmp_path, apply=True)
    args.command, args.model, args.name = "view-update", "x_example", "example.kanban"
    args.allow_unregistered_view_namespace = True
    spec: RpcRecord = {
        "arch_db": '<kanban><templates><t t-name="card"><field name="x_new"/></t></templates></kanban>'
    }
    queue_manual_view(rpc)
    plan = schema.build_plan(schema.SchemaClient(*rpc.connection()), args, spec)
    queue_manual_view(rpc, registered="installed" if registered_at_apply else None)
    if registered_at_apply:
        with pytest.raises(ValueError, match="registered modules"):
            schema.apply_plan(schema.SchemaClient(*rpc.connection()), args, plan)
        assert not rpc.mutations
        assert json.loads((tmp_path / "journal.json").read_text())["status"] == "requires_review"
    else:
        rpc.queue("ir.ui.view", "write", True)
        rpc.queue("ir.ui.view", "search_read", [{**manual_kanban(), **spec}])
        journal = schema.apply_plan(schema.SchemaClient(*rpc.connection()), args, plan)
        assert journal["status"] == "verified"
        assert [call.method for call in rpc.mutations] == ["write"]
    rpc.assert_complete()


def test_field_delete_checks_embedded_views_on_other_models() -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc, existing=True)
    rpc.queue("ir.model.fields", "search_read", [])
    rpc.queue(
        "ir.ui.view",
        "search_read",
        [
            {
                "id": 12,
                "model": "x_parent",
                "name": "parent.form",
                "active": False,
                "arch_db": '<form><field name="x_partner_id"><form><field name="x_reference"/></form></field></form>',
            }
        ],
    )
    rpc.queue(
        "x_parent",
        "fields_get",
        {
            "x_partner_id": {"type": "many2one", "relation": "res.partner"},
        },
    )
    args = schema.SchemaArgs()
    args.command, args.model, args.name = "field-delete", "res.partner", "x_reference"
    with pytest.raises(ValueError, match="references from views"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    assert ["model", "=", "res.partner"] not in schema.object_list(rpc.calls[-1].args[0])
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("related_model", ["res.partner", "x_other"])
def test_field_delete_resolves_same_named_fields_by_native_relation(related_model: str) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc, existing=True)
    rpc.queue("ir.model.fields", "search_read", [])
    rpc.queue(
        "ir.ui.view",
        "search_read",
        [
            {
                "id": 12,
                "model": "x_parent",
                "name": "parent.form",
                "active": True,
                "arch_db": '<form><field name="x_items"><list><field name="x_reference"/></list></field></form>',
            }
        ],
    )
    rpc.queue(
        "x_parent",
        "fields_get",
        {
            "x_items": {"type": "one2many", "relation": related_model},
        },
    )
    args = schema.SchemaArgs()
    args.command, args.model, args.name = "field-delete", "res.partner", "x_reference"
    if related_model == "res.partner":
        with pytest.raises(ValueError, match="references from views"):
            schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    else:
        plan = schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
        assert plan["action"] == "delete"
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    "arch",
    [
        '<data><xpath expr="//field[@name=\'x_reference\']" position="replace"/></data>',
        '<form><field name="x_name" invisible="x_reference == 0"/></form>',
    ],
)
def test_field_delete_keeps_ambiguous_view_expressions_blocked(arch: str) -> None:
    rpc = ScriptedRpc()
    queue_field_preview(rpc, existing=True)
    rpc.queue("ir.model.fields", "search_read", [])
    rpc.queue(
        "ir.ui.view",
        "search_read",
        [
            {
                "id": 12,
                "model": "x_other",
                "name": "other.form",
                "active": False,
                "arch_db": arch,
            }
        ],
    )
    args = schema.SchemaArgs()
    args.command, args.model, args.name = "field-delete", "res.partner", "x_reference"
    with pytest.raises(ValueError, match="references from views"):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    assert not rpc.mutations
    rpc.assert_complete()


def chatter_model(*, enabled: bool = False) -> RpcRecord:
    return {
        "id": 8,
        "name": "Example",
        "model": "x_example",
        "state": "manual",
        "access_ids": [11],
        "is_mail_thread": enabled,
        "is_mail_activity": False,
    }


@pytest.mark.parametrize("apply", [False, True])
def test_enable_chatter_cli_previews_or_rechecks_journals_and_verifies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], apply: bool
) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [chatter_model()])
    if apply:
        rpc.queue("ir.model", "search_read", [chatter_model()])
        rpc.queue("ir.model", "write", True)
        rpc.queue("ir.model", "search_read", [chatter_model(enabled=True)])
        rpc.queue(
            "x_example",
            "fields_get",
            {
                "message_ids": {"type": "one2many", "relation": "mail.message"},
                "message_follower_ids": {"type": "one2many", "relation": "mail.followers"},
                "message_partner_ids": {"type": "many2many", "relation": "res.partner"},
            },
        )
    argv = [
        "--target-url",
        "https://example.test",
        "--target-db",
        "example",
        "model-enable-chatter",
        "x_example",
    ]
    path = tmp_path / "chatter-journal.json"
    if apply:
        with pytest.raises(SystemExit):
            schema.main([*argv, "--apply"], connection_provider=rpc.connection)
        with pytest.raises(SystemExit):
            schema.main(
                [*argv, "--apply", "--confirm-db", "wrong", "--journal", str(path)],
                connection_provider=rpc.connection,
            )
        argv += ["--apply", "--confirm-db", "example", "--journal", str(path)]
    schema.main(argv, connection_provider=rpc.connection)
    output = json.loads(capsys.readouterr().out)
    if apply:
        assert output["status"] == "verified"
        assert json.loads(path.read_text(encoding="utf-8")) == output
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
        assert len(rpc.mutations) == 1
        assert rpc.mutations[0].args == [[8], {"is_mail_thread": True}]
    else:
        assert output["applied"] is False
        assert output["values"] == {"is_mail_thread": True}
        assert "cannot be disabled" in output["side_effect_warning"]
        assert not rpc.mutations
        assert not path.exists()
    rpc.assert_complete()


@pytest.mark.parametrize("case", ["builtin", "missing", "base", "enabled", "spec"])
def test_enable_chatter_refuses_unsupported_changes(tmp_path: Path, case: str) -> None:
    rpc = ScriptedRpc()
    args = arguments(tmp_path)
    args.command, args.model = "model-enable-chatter", "x_example"
    if case == "builtin":
        args.model = "res.partner"
    elif case != "spec":
        row = chatter_model(enabled=case == "enabled")
        if case == "base":
            row["state"] = "base"
        rpc.queue("ir.model", "search_read", [] if case == "missing" else [row])
    with pytest.raises(ValueError):
        schema.build_plan(
            schema.SchemaClient(*rpc.connection()),
            args,
            {"is_mail_thread": False} if case == "spec" else None,
        )
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize(
    "failure", ["stale", "lost_response", "readback", "missing_fields", "wrong_relation", "acl"]
)
def test_enable_chatter_failures_require_review_without_retry(tmp_path: Path, failure: str) -> None:
    rpc = ScriptedRpc()
    rpc.queue("ir.model", "search_read", [chatter_model()])
    rpc.queue("ir.model", "search_read", [chatter_model(enabled=failure == "stale")])
    if failure != "stale":
        rpc.queue(
            "ir.model",
            "write",
            RuntimeError("Unknown mutation outcome") if failure == "lost_response" else True,
        )
    if failure not in {"stale", "lost_response"}:
        after = chatter_model(enabled=failure != "readback")
        if failure == "acl":
            after["access_ids"] = [12]
        rpc.queue("ir.model", "search_read", [after])
    if failure in {"missing_fields", "wrong_relation"}:
        rpc.queue(
            "x_example",
            "fields_get",
            {}
            if failure == "missing_fields"
            else {"message_ids": {"type": "many2one", "relation": "mail.message"}},
        )
    args = arguments(tmp_path)
    args.command, args.model = "model-enable-chatter", "x_example"
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, None)
    with pytest.raises((ValueError, RuntimeError)):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == (0 if failure == "stale" else 1)
    rpc.assert_complete()


def attachment_arguments(tmp_path: Path) -> schema.SchemaArgs:
    args = arguments(tmp_path)
    args.command, args.model, args.record_id = "attachment-upload", "res.partner", 9
    args.file = tmp_path / "evidence.pdf"
    args.file.write_bytes(b"%PDF-1.7\nsynthetic attachment, no personal data\n")
    return args


def attachment_row(args: schema.SchemaArgs, *, duplicate: bool = False) -> RpcRecord:
    assert args.file is not None
    content = args.file.read_bytes()
    return {
        "id": 42,
        "name": "existing.pdf" if duplicate else args.file.name,
        "type": "binary",
        "res_model": "res.partner",
        "res_id": 9,
        "res_field": False,
        "public": False,
        "checksum": hashlib.sha1(content).hexdigest(),
        "file_size": len(content),
    }


@pytest.mark.parametrize("missing", [False, True])
def test_attachment_source_refuses_missing_or_empty_files(tmp_path: Path, missing: bool) -> None:
    rpc = ScriptedRpc()
    args = attachment_arguments(tmp_path)
    assert args.file is not None
    if missing:
        args.file.unlink()
    else:
        args.file.write_bytes(b"")
    with pytest.raises((FileNotFoundError, ValueError)):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    assert not rpc.calls
    rpc.assert_complete()


def queue_attachment_preview(
    rpc: ScriptedRpc,
    args: schema.SchemaArgs,
    *,
    duplicate: bool = False,
    changed_target: bool = False,
    failure: str | None = None,
) -> None:
    rpc.queue(
        "res.partner",
        "fields_get",
        {
            "id": {"type": "integer"},
            "write_date": {"type": "datetime"},
            "message_ids": {"type": "one2many"},
        },
    )
    rpc.queue(
        "res.partner",
        "search_read",
        []
        if failure == "missing"
        else [
            {
                "id": 9,
                "write_date": "2026-01-02 00:00:00" if changed_target else "2026-01-01 00:00:00",
            }
        ],
    )
    if failure == "missing":
        return
    rpc.queue(
        "ir.attachment",
        "fields_get",
        {
            **{name: {"type": "char"} for name in schema.ATTACHMENT_COLUMNS},
            "raw": {"type": "char" if failure == "unsupported" else "binary", "readonly": False},
        },
    )
    if failure == "unsupported":
        return
    row = attachment_row(args, duplicate=duplicate)
    if failure == "public":
        row["public"] = True
    rpc.queue(
        "ir.attachment",
        "search_read",
        [row, {**row, "id": 43}]
        if failure == "multiple"
        else [row]
        if duplicate or failure == "public"
        else [],
    )
    if failure in {"public", "multiple"}:
        return
    rpc.queue("ir.module.module", "search_read", [{"id": 1}] if failure == "automation" else [])


def queue_attachment_audit(rpc: ScriptedRpc, *, changed: bool = False) -> None:
    rpc.queue("mail.message", "search_read", [{"id": 99 if changed else 15}])
    rpc.queue("mail.mail", "search_read", [])


@pytest.mark.parametrize(
    ("apply", "duplicate", "structured"),
    [(False, False, True), (False, True, True), (True, False, True), (True, True, False)],
)
def test_attachment_cli_private_upload_or_checksum_reuse(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    apply: bool,
    duplicate: bool,
    structured: bool,
) -> None:
    rpc = ScriptedRpc()
    args = attachment_arguments(tmp_path)
    assert args.file is not None
    encoded = base64.b64encode(args.file.read_bytes()).decode("ascii")
    for _ in range(2 if apply else 1):
        queue_attachment_preview(rpc, args, duplicate=duplicate)
    if apply:
        queue_attachment_audit(rpc)
        if not duplicate:
            rpc.queue("ir.attachment", "create", 42)
        rpc.queue(
            "ir.attachment",
            "search_read",
            [
                {
                    **attachment_row(args, duplicate=duplicate),
                    "raw": {"content": encoded, "size": args.file.stat().st_size}
                    if structured
                    else encoded,
                }
            ],
        )
        queue_attachment_audit(rpc)
    argv = [
        "--target-url",
        args.target_url,
        "--target-db",
        args.target_db,
        "attachment-upload",
        args.model,
        "9",
        "--file",
        str(args.file),
    ]
    if apply:
        for options in (
            ["--apply"],
            ["--apply", "--confirm-db", "wrong", "--journal", str(args.journal)],
        ):
            with pytest.raises(SystemExit):
                schema.main([*argv, *options], connection_provider=rpc.connection)
            assert not rpc.calls
        argv += ["--apply", "--confirm-db", args.target_db, "--journal", str(args.journal)]
    schema.main(argv, connection_provider=rpc.connection)
    output = json.loads(capsys.readouterr().out)
    assert len(rpc.mutations) == (1 if apply and not duplicate else 0)
    duplicate_checks = [
        call
        for call in rpc.calls
        if call.model == "ir.attachment"
        and call.method == "search_read"
        and ["res_id", "=", 9] in schema.object_list(call.args[0])
    ]
    assert duplicate_checks
    if apply:
        assert output["status"] == "verified" and output["result"] == 42
        assert bool(output.get("no_change")) == duplicate
        assert output["after"]["name"] == ("existing.pdf" if duplicate else args.file.name)
        assert (
            output["chatter_before"]
            == output["chatter_after"]
            == {
                "mail.message": [15],
                "mail.mail": [],
            }
        )
        audits = [call for call in rpc.calls if call.model in {"mail.message", "mail.mail"}]
        assert all(
            call.args == [[["model", "=", "res.partner"], ["res_id", "in", [9]]]] for call in audits
        )
        journal_path = tmp_path / "journal.json"
        saved = journal_path.read_text(encoding="utf-8")
        assert json.loads(saved) == output and encoded not in saved and '"raw":' not in saved
        if os.name == "posix":
            assert journal_path.stat().st_mode & 0o777 == 0o600
        if not duplicate:
            assert rpc.mutations[0].args == [
                {
                    "name": args.file.name,
                    "type": "binary",
                    "res_model": "res.partner",
                    "res_id": 9,
                    "public": False,
                    "raw": encoded,
                }
            ]
            assert rpc.mutations[0].kwargs["context"] == {
                **schema.QUIET_CONTEXT,
                "lang": "en_US",
                "image_no_postprocess": True,
            }
    else:
        assert output["applied"] is False
        assert output["action"] == ("reuse" if duplicate else "create")
        assert output["values"]["public"] is False
        assert encoded not in json.dumps(output) and '"raw":' not in json.dumps(output)
    rpc.assert_complete()


@pytest.mark.parametrize("failure", ["missing", "unsupported", "public", "multiple", "automation"])
def test_attachment_preview_refuses_unsafe_targets_without_writes(
    tmp_path: Path, failure: str
) -> None:
    rpc = ScriptedRpc()
    args = attachment_arguments(tmp_path)
    queue_attachment_preview(rpc, args, failure=failure)
    with pytest.raises(ValueError):
        schema.build_plan(schema.SchemaClient(*rpc.connection()), args, None)
    assert not rpc.mutations
    rpc.assert_complete()


@pytest.mark.parametrize("change", ["target", "file", "duplicate"])
def test_attachment_apply_rechecks_source_target_and_duplicates(
    tmp_path: Path, change: str
) -> None:
    rpc = ScriptedRpc()
    args = attachment_arguments(tmp_path)
    queue_attachment_preview(rpc, args)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, None)
    if change == "file":
        assert args.file is not None
        args.file.write_bytes(b"changed after preview")
    queue_attachment_preview(
        rpc,
        args,
        changed_target=change == "target",
        duplicate=change == "duplicate",
    )
    with pytest.raises(ValueError, match="changed since preview"):
        schema.apply_plan(client, args, plan)
    assert not rpc.mutations
    assert (
        json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))["status"]
        == "requires_review"
    )
    rpc.assert_complete()


@pytest.mark.parametrize("failure", ["lost_response", "bytes", "owner", "public", "chatter"])
def test_attachment_failures_require_review_without_retry(tmp_path: Path, failure: str) -> None:
    rpc = ScriptedRpc()
    args = attachment_arguments(tmp_path)
    assert args.file is not None
    for _ in range(2):
        queue_attachment_preview(rpc, args)
    queue_attachment_audit(rpc)
    rpc.queue(
        "ir.attachment",
        "create",
        RuntimeError("Unknown upload outcome") if failure == "lost_response" else 42,
    )
    if failure != "lost_response":
        row = {
            **attachment_row(args),
            "raw": {
                "content": base64.b64encode(
                    b"changed by server" if failure == "bytes" else args.file.read_bytes()
                ).decode("ascii")
            },
        }
        if failure == "owner":
            row["res_id"] = 10
        if failure == "public":
            row["public"] = True
        rpc.queue("ir.attachment", "search_read", [row])
        if failure == "chatter":
            queue_attachment_audit(rpc, changed=True)
    client = schema.SchemaClient(*rpc.connection())
    plan = schema.build_plan(client, args, None)
    with pytest.raises((ValueError, RuntimeError)):
        schema.apply_plan(client, args, plan)
    journal = json.loads((tmp_path / "journal.json").read_text(encoding="utf-8"))
    assert journal["status"] == "requires_review"
    assert len(rpc.mutations) == 1 and rpc.mutations[0].method == "create"
    rpc.assert_complete()
