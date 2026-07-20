from paper_rag.socratic import (
    CONTRACTS,
    HINT_PROMPT_VERSION,
    PROMPT_TEMPLATES,
    prompt_version_for,
    render_contracts_for_review,
    render_hint_prompt,
)


def test_contracts_encode_all_four_disclosure_levels() -> None:
    assert list(CONTRACTS) == [1, 2, 3, 4]
    assert [contract.level for contract in CONTRACTS.values()] == [1, 2, 3, 4]
    assert all(contract.may and contract.must_not for contract in CONTRACTS.values())
    assert HINT_PROMPT_VERSION == "hint_v1"
    assert [prompt_version_for(level) for level in CONTRACTS] == [
        "hint_v1_n1",
        "hint_v1_n2",
        "hint_v1_n3",
        "hint_v1_n4",
    ]


def test_each_prompt_renders_only_its_level_may_classes() -> None:
    all_may = {item for contract in CONTRACTS.values() for item in contract.may}

    for level, contract in CONTRACTS.items():
        system, user = render_hint_prompt(
            level,
            statement="Show that the map is injective.",
            user_progress="I identified the kernel.",
            retrieval_context="Source A; Lemma 2; proof context.",
        )
        assert PROMPT_TEMPLATES[level]
        assert prompt_version_for(level) in system
        assert all(item in system for item in contract.may)
        assert all(item in system for item in contract.must_not)
        assert not any(item in system for item in all_may - set(contract.may))
        assert "Show that the map is injective." in user
        assert "I identified the kernel." in user
        assert "Source A; Lemma 2; proof context." in user


def test_ungrounded_prompt_carries_explicit_notice_and_no_fake_context() -> None:
    _, user = render_hint_prompt(
        1,
        statement="Prove the claim.",
        user_progress="",
        retrieval_context="must not appear",
        grounded=False,
    )
    assert "No analogous corpus material was found" in user
    assert "must not appear" not in user


def test_review_contract_text_uses_same_contract_source() -> None:
    exported = render_contracts_for_review()
    assert "contract_compliance" in exported
    for level, contract in CONTRACTS.items():
        assert f"N{level}" in exported
        assert all(item in exported for item in contract.may)
        assert all(item in exported for item in contract.must_not)
