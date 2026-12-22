import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from sqlalchemy import inspect

from backend.app.models import Base


def test_tables_created(engine):
    insp = inspect(engine)
    names = set(insp.get_table_names())
    assert {"restaurants", "dishes", "dish_allergens"} <= names


def test_check_constraints_present(engine):
    for table in ("restaurants", "dishes", "dish_allergens"):
        t = Base.metadata.tables[table]
        assert t.constraints, f"no constraints on {table}"


def test_indexes_present(engine):
    from sqlalchemy import inspect as insp_mod

    insp = insp_mod(engine)
    idx = {ix["name"] for ix in insp.get_indexes("dish_allergens")}
    assert "ix_dish_allergens_allergen_dish_id" in idx
