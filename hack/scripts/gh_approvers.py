"""Проверка дополнительных участников для одной привязки GitHub."""

import re

from local_config import Failure


PERMISSIONS = {"approve-development", "resume-development"}


def validate(approvers, owner_id, bots):
    if not isinstance(approvers, list):
        raise Failure("Передайте approvers как массив участников.")
    seen = {owner_id, *(bot["id"] for bot in bots.values())}
    for entry in approvers:
        if not isinstance(entry, dict) or entry.keys() != {"github_id", "permissions"}:
            raise Failure("Для каждого участника укажите только github_id и permissions.")
        user_id = entry["github_id"]
        if (not isinstance(user_id, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", user_id)
                or int(user_id) >= 2**63 or int(user_id) in seen):
            raise Failure("Укажите уникальные ID строками цифр без владельца и ботов приложений.")
        seen.add(int(user_id))
        rights = entry["permissions"]
        if (not isinstance(rights, list) or not rights
                or not all(isinstance(right, str) and right in PERMISSIONS for right in rights)
                or len(set(rights)) != len(rights)):
            raise Failure("Укажите approve-development, resume-development или оба права без повторов.")
