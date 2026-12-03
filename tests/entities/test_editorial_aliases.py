"""Editorial alias loading stays within the database's bound-parameter limit."""

from __future__ import annotations

from backfield_db import (
    BackfieldOrganization,
    Stylebook,
    StylebookPersonAlias,
    StylebookPersonCanonical,
)
from backfield_entities.canonical import editorial_aliases
from backfield_entities.canonical.editorial_aliases import load_person_editorial_alias_keys
from sqlmodel import Session, SQLModel, create_engine


def test_person_alias_keys_are_loaded_across_id_batches(monkeypatch) -> None:
    monkeypatch.setattr(editorial_aliases, "_ALIAS_ID_CHUNK_SIZE", 2)
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        org = BackfieldOrganization(name="Org", slug="org-editorial-aliases")
        session.add(org)
        session.commit()
        session.refresh(org)
        sb = Stylebook(
            organization_id=int(org.id),  # type: ignore[arg-type]
            slug="default",
            name="Default",
            is_default=True,
        )
        session.add(sb)
        session.commit()
        session.refresh(sb)
        canonical_ids: list[str] = []
        for index in range(5):
            canonical = StylebookPersonCanonical(
                stylebook_id=int(sb.id),  # type: ignore[arg-type]
                label=f"Person {index}",
                slug=f"person-{index}",
            )
            session.add(canonical)
            session.flush()
            session.add(
                StylebookPersonAlias(
                    person_canonical_id=str(canonical.id),
                    alias_text=f"Alias {index}",
                    normalized_alias=f"alias {index}",
                    provenance="stylebook_ui_manual",
                    suppressed=False,
                )
            )
            canonical_ids.append(str(canonical.id))
        session.commit()

        keys = load_person_editorial_alias_keys(session, canonical_ids=canonical_ids)

    assert {cid: set(value) for cid, value in keys.items()} == {
        cid: {f"alias {index}"} for index, cid in enumerate(canonical_ids)
    }
