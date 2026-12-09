"""permission set 与 account group 的注册表形状校验。

本模块只做纯校验。不读写文件、不选择、不启动，也不按品牌分支。
"""

from agent_coop.authority_guard import ConfigError

_PERMISSION_SET_KEYS = (
    "id",
    "permission_grants",
    "tools",
    "write_files",
    "subagents",
    "invocation",
)
_ACCOUNT_GROUP_KEYS = (
    "id",
    "capacity",
    "capacity_evidence",
    "model_call_limit",
)
_RESOURCE_POLICY_KEYS = (
    "id",
    "max_parallel",
    "model_call_limit",
)
_RELEASE_RULE_KEYS = ("accept", "supervise")
_ACCEPT_KEYS = ("authority_duty",)
_SUPERVISE_KEYS = ("casts_content_vote",)
_INVOCATION_KEYS = ("executable", "argv")
_GRANT_VALUES = (
    ("read",),
    ("read", "author"),
    ("read", "verify"),
)
_ARGV_FLAGS = (
    "--model",
    "--profile",
    "--permission",
    "--cwd",
    "--env",
    "--fallback",
)

_MISSING_KEY = "missing_field"
_UNKNOWN_KEY = "unknown_field"
_INVALID_TYPE = "type_invalid"
_GRANTS = "permission_combination_invalid"
_EXECUTABLE = "invocation_executable_mismatch"
_ARGV_FORBIDDEN = "invocation_argv_forbidden"
_CAPACITY = "capacity_evidence_mismatch"
_RESOURCE_POLICY = "resource_policy_invalid"
_ACCEPT_AUTHORITY = "policy_accept_authority_invalid"
_SUPERVISE_VOTE = "policy_supervise_content_vote_invalid"


def _classify(value, exact_keys):
    """要求 value 恰好包含 exact_keys。缺键先于未知键。"""
    if type(value) is not dict:
        raise ConfigError(_INVALID_TYPE)
    for key in exact_keys:
        if key not in value:
            raise ConfigError(_MISSING_KEY)
    allowed = set(exact_keys)
    for key in value:
        if key not in allowed:
            raise ConfigError(_UNKNOWN_KEY)
    return value


def _require_string(value):
    """严格非空 str。"""
    if type(value) is not str or value == "":
        raise ConfigError(_INVALID_TYPE)
    return value


def _require_bool(value):
    """严格 bool，拒绝 0/1。"""
    if type(value) is not bool:
        raise ConfigError(_INVALID_TYPE)
    return value


def _require_int(value, allow_null):
    """严格 int。bool、float、str 不能冒充；allow_null 时接受 None。"""
    if value is None and allow_null:
        return value
    if type(value) is not int:
        raise ConfigError(_INVALID_TYPE)
    return value


def _require_unique_strings(value, duplicate_code):
    """字符串数组且元素唯一。"""
    if type(value) is not list:
        raise ConfigError(_INVALID_TYPE)
    seen = set()
    for item in value:
        if type(item) is not str or item == "":
            raise ConfigError(_INVALID_TYPE)
        if item in seen:
            raise ConfigError(duplicate_code)
        seen.add(item)
    return value


def _require_grants(value):
    """permission_grants 只允许三种精确列表。"""
    if type(value) is not list or any(type(item) is not str for item in value):
        raise ConfigError(_INVALID_TYPE)
    if tuple(value) not in _GRANT_VALUES:
        raise ConfigError(_GRANTS)
    return value


def _argv_flag_code(argv):
    """按计划顺序返回首个被禁用的 argv 稳定码。"""
    for flag in _ARGV_FLAGS:
        for item in argv:
            if item == flag or item.startswith(flag + "="):
                return _ARGV_FORBIDDEN
    return None


def _require_invocation(value, executable):
    """invocation 为 null，或 exact executable/argv 且可执行文件与解释器一致。"""
    if value is None:
        return None
    _classify(value, _INVOCATION_KEYS)
    if type(value["executable"]) is not str or type(executable) is not str:
        raise ConfigError(_INVALID_TYPE)
    if value["executable"] != executable:
        raise ConfigError(_EXECUTABLE)
    argv = value["argv"]
    if type(argv) is not list or any(type(item) is not str for item in argv):
        raise ConfigError(_INVALID_TYPE)
    code = _argv_flag_code(argv)
    if code is not None:
        raise ConfigError(code)
    return value


def _require_capacity_evidence(capacity, evidence):
    """null 容量只配对 unknown；int 容量要求非空且不是 unknown。"""
    if capacity is None:
        if evidence != "unknown":
            raise ConfigError(_CAPACITY)
        return evidence
    if type(evidence) is not str or evidence == "" or evidence == "unknown":
        raise ConfigError(_CAPACITY)
    return evidence


def _require_section(document, name):
    """读取文档中的注册表数组。"""
    if type(document) is not dict or name not in document:
        raise ConfigError(_MISSING_KEY)
    section = document[name]
    if type(section) is not list:
        raise ConfigError(_INVALID_TYPE)
    return section


def _interpreter_executable(document):
    """读取已声明的解释器可执行文件。"""
    interpreter = document.get("interpreter") if type(document) is dict else None
    if type(interpreter) is not dict or "executable" not in interpreter:
        raise ConfigError(_MISSING_KEY)
    return interpreter["executable"]


def validate_permission_sets(document):
    """校验 permission_sets 的精确键、授权、工具、子代理与 invocation。"""
    executable = _interpreter_executable(document)
    for item in _require_section(document, "permission_sets"):
        _classify(item, _PERMISSION_SET_KEYS)
        _require_string(item["id"])
        _require_grants(item["permission_grants"])
        _require_unique_strings(item["tools"], "tools_invalid")
        _require_unique_strings(item["write_files"], "write_files_invalid")
        _require_bool(item["subagents"])
        _require_invocation(item["invocation"], executable)


def validate_account_groups(document):
    """校验 account_groups 的精确键、整数容量与证据配对。"""
    for item in _require_section(document, "account_groups"):
        _classify(item, _ACCOUNT_GROUP_KEYS)
        _require_string(item["id"])
        capacity = _require_int(item["capacity"], allow_null=True)
        _require_int(item["model_call_limit"], allow_null=True)
        _require_capacity_evidence(capacity, item["capacity_evidence"])


def _require_positive_int(value):
    """严格正整数。bool/float/str 为 type_invalid；0 与负数另计。"""
    number = _require_int(value, allow_null=False)
    if number <= 0:
        raise ConfigError(_RESOURCE_POLICY)
    return number


def validate_resource_policies(document):
    """校验 resource_policies：非空 id、正整数并行度、null 或严格整数调用上限。"""
    for item in _require_section(document, "resource_policies"):
        _classify(item, _RESOURCE_POLICY_KEYS)
        _require_string(item["id"])
        _require_positive_int(item["max_parallel"])
        _require_int(item["model_call_limit"], allow_null=True)


def validate_release_rules(document):
    """校验 release_rules 的 accept/supervise 精确嵌套对象。"""
    if type(document) is not dict or "release_rules" not in document:
        raise ConfigError(_MISSING_KEY)
    rules = _classify(document["release_rules"], _RELEASE_RULE_KEYS)
    accept = _classify(rules["accept"], _ACCEPT_KEYS)
    supervise = _classify(rules["supervise"], _SUPERVISE_KEYS)
    if accept["authority_duty"] != "accept":
        raise ConfigError(_ACCEPT_AUTHORITY)
    if supervise["casts_content_vote"] is not False:
        raise ConfigError(_SUPERVISE_VOTE)


def validate_registry_sections(document):
    """按序校验当前切片的注册表。"""
    validate_permission_sets(document)
    validate_account_groups(document)
    validate_resource_policies(document)
    validate_release_rules(document)
