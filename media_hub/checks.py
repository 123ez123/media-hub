"""技能文首里声明的确定性检查。词表和正则都在 SKILL.md，不写死在业务分支里。"""

from __future__ import annotations

import re

from media_hub.decisions import load_entries

SEVERITY_RANK = {"suggestion": 1, "important": 2, "block": 3}


def wont_do_hit(app, event: dict) -> dict | None:
    blob = "\n".join(
        [
            event.get("title") or "",
            event.get("summary") or "",
            event.get("url") or "",
        ]
    ).lower()
    for entry in load_entries(app):
        if entry.get("status") != "wont_do":
            continue
        for keyword in entry.get("match") or []:
            if keyword and str(keyword).lower() in blob:
                return entry
    return None


def _sentence_around(text: str, index: int) -> str:
    start = index
    while start > 0 and text[start - 1] not in "。！？\n":
        start -= 1
    end = index
    while end < len(text) and text[end] not in "。！？\n":
        end += 1
    return text[start:end]


def _number_sourced(number: str, text: str, index: int, claims: list[dict]) -> bool:
    normalized = re.sub(r"\s+", "", number)
    for claim in claims or []:
        claim_number = re.sub(r"\s+", "", str(claim.get("number") or ""))
        source = str(claim.get("source_url") or "")
        if not claim_number or not source.startswith("http"):
            continue
        if claim_number == normalized or claim_number in normalized or normalized in claim_number:
            return True
    sentence = _sentence_around(text, index)
    return bool(re.search(r"https?://", sentence))


def apply_local_checks(
    skill: dict,
    *,
    text: str,
    claims: list[dict] | None = None,
    source_url: str = "",
    must_cite: bool = False,
    source_text: str = "",
    source_text_status: str = "",
) -> list[dict]:
    issues: list[dict] = []
    claims = claims or []
    for check in skill.get("local_checks") or []:
        kind = check.get("type")
        severity = check.get("severity") or "suggestion"
        if kind == "forbidden_phrases":
            for phrase in check.get("phrases") or []:
                if phrase and phrase in (text or ""):
                    issues.append(
                        {
                            "severity": severity,
                            "code": "forbidden_phrase",
                            "message": f"出现禁用的 AI 腔用语「{phrase}」",
                            "span": phrase,
                        }
                    )
        elif kind == "unsourced_numbers":
            pattern = check.get("pattern") or r"\d+(?:\.\d+)?\s*(?:%|％|倍|美元|美金|元|块|万元|亿)"
            for match in re.finditer(pattern, text or ""):
                number = match.group(0)
                if _number_sourced(number, text, match.start(), claims):
                    continue
                issues.append(
                    {
                        "severity": severity,
                        "code": "unsourced_number",
                        "message": f"数字「{number}」没有出处",
                        "span": number,
                    }
                )
        elif kind == "numbers_in_source":
            from media_hub.numbers import number_issues

            if source_text_status not in {"ok", "missing"} and not source_text:
                continue
            missing = source_text_status == "missing" or not source_text
            for token in number_issues(text or "", "" if missing else source_text):
                if missing:
                    issues.append(
                        {
                            "severity": severity,
                            "code": "number_without_source_text",
                            "message": f"没有原文，不能写数字「{token}」",
                            "span": token,
                        }
                    )
                else:
                    issues.append(
                        {
                            "severity": severity,
                            "code": "number_not_in_source",
                            "message": f"数字「{token}」不在原文里",
                            "span": token,
                        }
                    )
        elif kind == "cite_source":
            if must_cite and source_url:
                cited = source_url in (text or "") or any(
                    source_url in str(claim.get("source_url") or "") for claim in claims
                )
                if not cited:
                    issues.append(
                        {
                            "severity": severity,
                            "code": "missing_source",
                            "message": f"没有引用原始出处 {source_url}",
                            "span": source_url,
                        }
                    )
        elif kind == "missing_question":
            if text and "?" not in text and "？" not in text:
                issues.append(
                    {
                        "severity": severity,
                        "code": "missing_question",
                        "message": "正文里没有问号，互动问题不明显",
                        "span": "",
                    }
                )
    return issues


def normalize_severity(value: str) -> str:
    mapping = {
        "block": "block",
        "阻断": "block",
        "important": "important",
        "重要": "important",
        "suggestion": "suggestion",
        "建议": "suggestion",
    }
    if value not in mapping:
        raise ValueError(value)
    return mapping[value]


def merge_issues(model_issues: list[dict], local_issues: list[dict]) -> list[dict]:
    """本地阻断不能被模型的「通过」盖掉。同一处保留更重的级别。"""
    merged: list[dict] = []
    seen: dict[tuple, int] = {}
    for issue in list(model_issues) + list(local_issues):
        key = (issue.get("code") or "", issue.get("span") or "", issue.get("message") or "")
        rank = SEVERITY_RANK.get(issue.get("severity"), 0)
        if key in seen and SEVERITY_RANK.get(merged[seen[key]].get("severity"), 0) >= rank:
            continue
        if key in seen:
            merged[seen[key]] = issue
        else:
            seen[key] = len(merged)
            merged.append(issue)
    return merged


def blocking(issues: list[dict]) -> list[dict]:
    return [issue for issue in issues if issue.get("severity") in {"block", "important"}]
