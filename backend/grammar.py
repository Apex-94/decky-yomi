"""Deterministic Japanese grammar and particle explanations from UniDic morphemes."""

PARTICLE_ROLES = {
    "は": "topic marker — introduces what the sentence is about",
    "が": "subject marker — marks the grammatical subject or new focus",
    "を": "direct object marker — marks the target of an action",
    "に": "location / target / indirect object / time marker",
    "で": "means / location of action / reason marker",
    "へ": "direction marker — indicates movement toward a target",
    "と": "quotation / 'with' / exhaustive 'and' marker",
    "も": "inclusive particle — 'also', 'too', 'even'",
    "の": "Can link nouns, turn a clause into a noun, or mark the subject of a clause that describes a noun.",
    "から": "'from' / 'because' marker",
    "まで": "'until' / 'up to' limit marker",
    "より": "comparison marker ('than') or formal 'from'",
    "て": "connective form linking actions, states, or requests",
    "ね": "sentence-final particle seeking agreement or confirmation",
    "よ": "sentence-final particle adding emphasis or new information",
    "か": "question or uncertainty marker",
    "な": "prohibition ('don't') or reflective sentence-final particle",
    "わ": "soft emphatic sentence-final particle",
    "ぞ": "assertive casual sentence-final particle",
    "ぜ": "casual camaraderie/emphatic sentence-final particle",
}


def explain_particle(word: dict) -> dict | None:
    """Return a concise grammatical explanation for a particle token."""
    surface = word.get("surface", "")
    pos = word.get("pos", "")
    if not pos.startswith("助詞"):
        return None
    meaning = PARTICLE_ROLES.get(surface)
    if not meaning:
        sub = pos.split(",")[1] if "," in pos else "助詞"
        meaning = f"grammatical particle ({sub})"
    return {
        "summary": f"{surface} — particle",
        "steps": [surface],
        "notes": [meaning],
        "ambiguity": "",
    }


def _surface_stem(parts: list[dict]) -> str:
    return "".join(p["surface"] for p in parts)


def _base_form(part: dict) -> str:
    return part.get("base") or part.get("lemma") or part.get("surface", "")


def _polite_non_past(base: str, pos: str) -> str:
    if base == "来る":
        return "来ます"
    if base == "する":
        return "します"
    if pos.startswith("形容詞"):
        return f"{base}です"
    return base


def _te_form_join(stem_part: dict, conn_part: dict) -> str:
    return stem_part["surface"] + conn_part["surface"]


def explain_word_grammar(parts: list[dict], prev_word: dict | None = None, next_word: dict | None = None) -> dict | None:
    """Build deterministic grammar notes for inflected verbs/adjectives or particles.

    Returns None for uninflected nouns/adverbs or non-matching lookalikes.
    """
    if not parts:
        return None
    if len(parts) == 1:
        return explain_particle(parts[0])

    first = parts[0]
    first_pos = first.get("pos", "")
    if not first_pos.startswith(("動詞", "形容詞", "形状詞", "名詞")):
        return None

    # Only explain predicates/copula chains when an auxiliary or connective suffix is present.
    has_aux_or_conn = any(
        p.get("pos", "").startswith(("助動詞", "助詞,接続助詞", "動詞,非自立"))
        for p in parts[1:]
    )
    if not has_aux_or_conn:
        return None

    surface = _surface_stem(parts)
    base = _base_form(first)
    notes: list[str] = []
    steps: list[str] = [base]
    ambiguity = ""

    # 1) てしまう / ちゃう / じゃう completion + contraction
    chau_idx = next(
        (
            i for i, p in enumerate(parts[1:], start=1)
            if p.get("pos", "").startswith(("助動詞", "動詞,非自立"))
            and (_base_form(p) in ("ちゃう", "じゃう", "しまう") or p.get("surface", "").startswith(("ちゃ", "じゃ")))
            and (
                _base_form(p) in ("ちゃう", "じゃう", "しまう")
                or (i > 0 and parts[i - 1].get("pos", "").startswith("動詞"))
            )
        ),
        None,
    )
    if chau_idx is not None:
        aux = parts[chau_idx]
        aux_base = _base_form(aux)
        is_past = any(p.get("pos", "").startswith("助動詞") and _base_form(p) == "た" for p in parts[chau_idx:])
        if aux_base in ("ちゃう", "じゃう"):
            te_char = "で" if aux_base == "じゃう" else "て"
            full_aux = "しまった" if is_past else "しまう"
            contracted_aux = ("じゃ" if te_char == "で" else "ちゃ") + ("った" if is_past else "う")
            expanded = f"{first['surface']}{te_char}{full_aux}"
            if expanded not in steps:
                steps.append(expanded)
            if surface != expanded:
                steps.append(surface)
            notes.append(
                f"「{contracted_aux}」 contracts 「{te_char}{full_aux}」, indicating completion; "
                "regret or an unintended result depends on context."
            )
        else:
            steps.append(surface)
            notes.append(
                "「てしまう」 expresses completion of an action; regret or an unintended outcome depends on context."
            )

    # 2) ている / てる progressive or resultant state
    iru_idx = next(
        (
            i for i in range(1, len(parts))
            if parts[i].get("pos", "").startswith("動詞,非自立")
            and _base_form(parts[i]) == "いる"
            and parts[i - 1].get("pos", "").startswith("助詞,接続助詞")
            and parts[i - 1].get("surface") in ("て", "で")
        ),
        None,
    )
    if iru_idx is not None:
        if surface not in steps:
            steps.append(surface)
        notes.append("「ている」 expresses an ongoing action or a continuing state resulting from an action.")

    # 3) Potential / passive ambiguity for られる / れる
    rareru_idx = next(
        (
            i for i, p in enumerate(parts[1:], start=1)
            if p.get("pos", "").startswith("助動詞") and _base_form(p) in ("られる", "れる")
        ),
        None,
    )
    if rareru_idx is not None:
        if surface not in steps:
            steps.append(surface)
        notes.append("Contains 「られる／れる」 (potential or passive auxiliary).")
        if prev_word and prev_word.get("surface") in ("に", "から") and prev_word.get("pos", "").startswith("助詞"):
            ambiguity = "Preceded by agent marker 「に／から」, which favors a passive interpretation."
        else:
            ambiguity = (
                "「られる／れる」 can express potential ('can / able to') or passive ('be ...-ed'); "
                "the exact interpretation depends on context."
            )

    # 4) Polite auxiliary ます / です
    has_polite = any(
        p.get("pos", "").startswith("助動詞") and _base_form(p) in ("ます", "です")
        for p in parts[1:]
    )
    if has_polite:
        if surface not in steps:
            steps.append(surface)
        notes.append("Polite form (「ます／です」).")

    # 5) Negative auxiliary ない / ぬ / ず (skip standalone い-adjectives like 危ない)
    has_negative = any(
        p.get("pos", "").startswith("助動詞") and _base_form(p) in ("ない", "ぬ", "ず")
        for p in parts[1:]
    ) or any(
        p.get("surface") in ("ません", "ませんでした")
        for p in parts[1:]
    )
    if has_negative:
        if surface not in steps:
            steps.append(surface)
        notes.append("Negative form.")

    # 6) Past tense auxiliary た / だ
    has_past = any(
        p.get("pos", "").startswith("助動詞") and _base_form(p) == "た"
        for p in parts[1:]
    ) or any(p.get("surface") in ("ました", "でした") for p in parts[1:])
    if has_past:
        if surface not in steps:
            steps.append(surface)
        notes.append("Past tense.")

    if not notes:
        return None

    return {
        "summary": " → ".join(steps),
        "steps": steps,
        "notes": notes,
        "ambiguity": ambiguity,
    }
