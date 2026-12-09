"""自查飞书应用已开通的权限。

用法：
    .venv/bin/python -m feishu_bridge.core.check_scopes

调 GET /open-apis/application/v6/scopes（lark-oapi SDK 里
application.v6 Scope.list 的接口地址与模型已核对：返回
data.scopes[]，每项 {scope_name, grant_status, scope_type}，
grant_status===1 表示已授权），按功能分组输出 bridge 用得上
的权限清单，每项标 已开通（tenant） / 仅 user 身份 / 未开通 /
未测（接口没返回该权限，无法判断），最后给汇总行。
注意：同一权限名可能在 tenant 与 user 两种身份下各出现一次。
桥用 tenant token 调接口，原则上要 tenant 身份的授权；但有些接口
接受任一满足的 scope，旧名 scope 以 tenant 开通时也能顶上，
所以“仅 user”只作提醒，最终以实际调用为准。

凭证只从 .env 读（FEISHU_APP_ID / FEISHU_APP_SECRET），不打印。
失败时打印飞书返回的 code/msg/log_id 并以非零退出；若报
99991672，把缺的权限名如实记下来，不反复重试。
"""
import os
import sys

from feishu_bridge.core.feishu_api import (FeishuError, api_request, fail_error,  # noqa: E402
                        get_tenant_access_token)
from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"))

# bridge 用得上的权限清单（按功能分组；权限名以接口实际返回的
# 飞书新版命名为准，旧名见 research/clawdbot-feishu-extraction-2026-12-03.md §1）。
GROUPS = [
    ("消息", [
        ("im:message", "收发消息"),
        ("im:message.p2p_msg:readonly", "读私聊消息"),
        ("im:message.p2p_msg:get_as_user", "以用户身份读私聊"),
        ("im:message.group_at_msg:readonly", "收群 @ 消息"),
        ("im:message.group_msg", "读群聊历史（群聊回补/纪要；敏感权限，P0 申请，见 R-F1-12）"),
        ("im:message.group_msg:get_as_user", "以用户身份读群消息（旧名 im:message.group_msg 未返回）"),
        ("im:message:send_as_bot", "以机器人身份发消息"),
        ("im:message:readonly", "读消息历史"),
        ("im:message:update", "编辑已发消息"),
        ("im:message:recall", "撤回已发消息"),
        ("im:message.pins:read", "读置顶消息"),
        ("im:message.pins:write_only", "置顶消息"),
        ("im:resource", "上传/下载图片与文件"),
    ]),
    ("表情与加急", [
        ("im:message.reactions:read", "查看消息表情"),
        ("im:message.reactions:write_only", "给消息加表情（Typing 指示用）"),
        ("im:message.urgent", "消息加急（应用内）"),
        ("im:message.urgent:sms", "消息加急（短信）"),
        ("im:message.urgent:phone", "消息加急（电话）"),
        ("im:message.urgent.status:write", "写加急状态"),
    ]),
    ("群聊", [
        ("im:chat:create", "建群（2026-12-03 前清单漏了这一项，致群聊缺失未被发现）"),
        ("im:chat:create_by_user", "以用户身份建群"),
        ("im:chat", "群管理（旧名，建群/读群等 tenant 身份）"),
        ("im:chat:readonly", "读群信息（旧名，接口报错时列出的可接受 scope 之一）"),
        ("im:chat:read", "读群信息（旧名 im:chat:readonly）"),
        ("im:chat:update", "更新群信息（旧名 im:chat）"),
        ("im:chat.group_info:readonly", "读群信息（tenant 身份）"),
        ("im:chat.members:read", "读群成员（旧名 im:chat.members；注意 scope_type）"),
        ("im:chat.announcement:read", "读群公告"),
        ("im:chat.announcement:write_only", "写群公告（旧名 im:chat.announcement）"),
    ]),
    ("文档", [
        ("docx:document:readonly", "读云文档"),
        ("docx:document", "创建/编辑云文档"),
        ("docx:document:create", "创建云文档"),
        ("docx:document:write_only", "写云文档"),
        ("docx:document.block:convert", "Markdown 转文档块（写文档必需）"),
        ("docs:document.comment:read", "读文档评论"),
        ("docs:document.comment:create", "创建文档评论"),
        ("docs:document.comment:update", "更新文档评论"),
        ("docs:document.media:download", "下载文档内媒体"),
        ("docs:document.media:upload", "上传文档内媒体"),
        ("docs:document:export", "导出文档"),
        ("docs:document:copy", "复制文档"),
    ]),
    ("云盘", [
        ("drive:drive:readonly", "读云盘文件"),
        ("drive:drive", "写云盘文件"),
        ("drive:drive.metadata:readonly", "读云盘元数据"),
        ("drive:drive.search:readonly", "搜索云盘"),
        ("drive:drive:version", "管理文件版本"),
        ("drive:file:download", "下载云盘文件"),
        ("drive:file:upload", "上传云盘文件"),
        ("drive:permission", "管理文件协作者权限（敏感；自动分享文档用）"),
    ]),
    ("知识库", [
        ("wiki:space:read", "读知识库空间"),
        ("wiki:space:retrieve", "获取知识库空间详情"),
        ("wiki:space:write_only", "写知识库空间"),
        ("wiki:node:read", "读知识库节点"),
        ("wiki:node:retrieve", "获取知识库节点详情"),
        ("wiki:node:create", "创建知识库节点"),
        ("wiki:node:move", "移动知识库节点"),
        ("wiki:node:copy", "复制知识库节点"),
    ]),
    ("多维表格", [
        ("bitable:app", "多维表格读写（旧名；2026-12-03 实测 tenant 已开通，可顶 base:* 新名）"),
        ("bitable:app:readonly", "多维表格只读（旧名）"),
        ("base:app:read", "读多维表格应用（旧名 bitable:app:readonly）"),
        ("base:app:create", "创建多维表格应用"),
        ("base:app:update", "更新多维表格应用"),
        ("base:table:read", "读数据表"),
        ("base:table:create", "创建数据表"),
        ("base:table:update", "更新数据表"),
        ("base:table:delete", "删除数据表"),
        ("base:record:retrieve", "读记录"),
        ("base:record:create", "创建记录"),
        ("base:record:update", "更新记录"),
        ("base:record:delete", "删除记录"),
        ("base:field:read", "读字段"),
        ("base:field:create", "创建字段"),
        ("base:field:update", "更新字段"),
        ("base:field:delete", "删除字段"),
        ("base:view:read", "读视图"),
        ("base:view:write_only", "写视图"),
    ]),
    ("电子表格", [
        ("sheets:spreadsheet:read", "读电子表格"),
        ("sheets:spreadsheet:create", "创建电子表格"),
        ("sheets:spreadsheet:write_only", "写电子表格"),
        ("sheets:spreadsheet.meta:read", "读电子表格元数据"),
    ]),
    ("任务", [
        ("task:task:read", "读任务"),
        ("task:task:write", "写任务"),
        ("task:task:writeonly", "只写任务"),
        ("task:tasklist:read", "读任务清单"),
        ("task:tasklist:write", "写任务清单"),
        ("task:comment:read", "读任务评论"),
        ("task:comment:write", "写任务评论"),
        ("task:attachment:read", "读任务附件"),
        ("task:attachment:write", "写任务附件"),
    ]),
    ("日历", [
        ("calendar:calendar:read", "读日历"),
        ("calendar:calendar.event:read", "读日程"),
        ("calendar:calendar.event:create", "创建日程"),
        ("calendar:calendar.event:update", "更新日程"),
        ("calendar:calendar.event:delete", "删除日程"),
        ("calendar:calendar.event:reply", "回复日程邀请"),
        ("calendar:calendar.free_busy:read", "读空闲忙碌"),
    ]),
    ("联系人", [
        ("contact:user.base:readonly", "取用户基本信息（区分说话人）"),
        ("contact:user.basic_profile:readonly", "取用户基础资料"),
        ("contact:user.employee_id:readonly", "取员工工号"),
        ("contact:user:search", "搜索用户"),
        ("contact:contact.base:readonly", "读通讯录基础信息"),
    ]),
]
STATUS_GRANTED = "已开通"
STATUS_PENDING = "未开通"
STATUS_UNKNOWN = "未测"
STATUS_USER_ONLY = "仅user"


def fetch_scope_maps():
    """调飞书接口，返回 (granted, seen)。

    granted: scope_name -> {scope_type}（grant_status==1 的身份）；
    seen: scope_name -> {scope_type}（接口返回过的全部身份）。
    失败时抛 FeishuError（调用方处理）。
    """
    token = get_tenant_access_token()
    data = api_request("GET", "/application/v6/scopes", token,
                       "list application scopes")
    # 同一权限名可能出现两次，scope_type 分别为 tenant / user。
    # 桥用 tenant token 调接口，只有 tenant 身份的授权才算数；
    # 旧版把同名项折叠成一条，才漏掉了 im:chat:create 的缺失和
    # im:chat.members:read 只有 user 身份的问题（2026-12-03 实测）。
    granted = {}
    seen = {}
    for item in (data or {}).get("scopes") or []:
        name = item.get("scope_name")
        seen.setdefault(name, set()).add(item.get("scope_type"))
        if item.get("grant_status") == 1:
            granted.setdefault(name, set()).add(item.get("scope_type"))
    return granted, seen


def status_of(scope_name, granted, seen):
    """单个权限的状态：已开通（tenant）/ 仅user / 未开通 / 未测。"""
    types = granted.get(scope_name) or set()
    if "tenant" in types:
        return STATUS_GRANTED
    if "user" in types:
        return STATUS_USER_ONLY
    if scope_name not in seen:
        return STATUS_UNKNOWN
    return STATUS_PENDING


def main() -> None:
    try:
        granted, seen = fetch_scope_maps()
    except FeishuError as e:
        fail_error(e, "list application scopes")

    listed = {name for _, items in GROUPS for name, _ in items}
    n_granted = n_pending = n_unknown = n_user_only = 0
    print("飞书应用权限自查（tenant 身份为准；桥用 tenant token 调接口）")
    print("=" * 60)
    for group_name, items in GROUPS:
        print(f"\n[{group_name}]")
        for scope_name, desc in items:
            status = status_of(scope_name, granted, seen)
            types = granted.get(scope_name) or set()
            if status == STATUS_GRANTED:
                n_granted += 1
                detail = "tenant" + ("+user" if "user" in types else "")
            elif status == STATUS_USER_ONLY:
                # 只开了 user 身份。注意：这不等于 tenant 调用一定失败——
                # 有些接口接受任一满足的 scope，旧名 scope（如 bitable:app）
                # 以 tenant 身份开通时也能顶上（2026-12-03 实测：base:app:create
                # 仅 user，但 bitable:app 是 tenant，建表照样成功）。
                # 反例是 im:chat.members:read：仅 user，tenant 调 is_in_chat
                # 确实报 99991672。所以“仅 user”只作提醒，以实际调用为准。
                n_user_only += 1
                detail = "user（tenant 调用可能受限，以实测为准）"
            elif status == STATUS_UNKNOWN:
                n_unknown += 1
                detail = ""
            else:
                n_pending += 1
                detail = ""
            mark = {"已开通": "✓", "未开通": "✗", "未测": "?", "仅user": "!"}.get(status, "?")
            print(f"  {mark} {status:<4} {scope_name:<38} {desc}  {detail}")

    extra = sorted(set(seen) - listed)
    if extra:
        print("\n[其他：接口返回但未列入清单]")
        for scope_name in extra:
            types = granted.get(scope_name) or set()
            status = STATUS_GRANTED if "tenant" in types else (
                STATUS_USER_ONLY if "user" in types else STATUS_PENDING)
            print(f"  {status:<4} {scope_name}  {sorted(types)}")

    total = n_granted + n_pending + n_unknown + n_user_only
    print("\n" + "=" * 60)
    print(f"汇总：清单 {total} 项，{n_granted} 已开通（tenant），"
          f"{n_user_only} 仅 user 身份，{n_pending} 未开通，{n_unknown} 未测")
    print("注：未测 = 接口未返回该权限名（未申请或已更名），不代表一定未开通；"
          "仅 user 身份 = 该权限名下只有 user 身份授权，tenant 调用是否可用"
          "取决于接口是否接受其他 tenant 已开通的 scope（旧名常可顶上），以实测为准。")
    if n_pending or n_user_only:
        print("未开通 / 仅 user 身份的权限需在飞书开放平台后台开通 tenant 身份"
              "并发布新版本后才生效。")


if __name__ == "__main__":
    main()
