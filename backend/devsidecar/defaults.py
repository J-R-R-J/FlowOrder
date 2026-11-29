"""DevSidecar 内置默认配置与插件注册表。

数据来源（只读参考）：

- ``core/src/config/index.js``：``defaultConfig`` 的结构、官方规则里的代表性子集；
- ``core/src/modules/plugin/*/config.js``：各插件的默认配置（名称/开关/needUnlock 等）；
- ``core/src/modules/plugin/index.js``：插件注册顺序（node、git、pip、xget、overwall、share、free_eye）。

已知差异（详见 ``backend/devsidecar/config.py`` 模块文档）：官方规则大表（拦截、预设 IP）
未整体移植，只保留结构一致的少量代表性条目；数组按 JSON 语义整体覆盖，不做 lodash 的按位合并。
"""

from __future__ import annotations

import copy

# 官方共享远程配置地址（core/src/config/index.js:23）
OFFICIAL_REMOTE_CONFIG_URL = "https://ds-official-config.bestar.de5.net/remote_config.json5"

# 插件注册顺序，对应 core/src/modules/plugin/index.js 的导出顺序
PLUGIN_KEYS: tuple[str, ...] = (
    "node",
    "git",
    "pip",
    "xget",
    "overwall",
    "share",
    "free_eye",
)

# 各插件 config.js 的默认字段（只保留本模块用到的名字/开关/解锁标记）
PLUGIN_DEFAULTS: dict[str, dict[str, object]] = {
    "node": {
        "name": "NPM加速",
        "enabled": False,
        "tip": "如果你没有安装nodejs则不需要启动它",
        "setting": {"command": "npm", "registry": "https://registry.npmjs.org"},
    },
    "git": {
        "name": "Git.exe代理",
        "enabled": False,
        "tip": "如果你没有安装git命令行则不需要启动它",
        "setting": {"sslVerify": True},
    },
    "pip": {
        "name": "PIP加速",
        "statusOff": True,
        "enabled": None,  # 没有开关
        "tip": "如果你没有安装pip则不需要启动它",
        "setting": {"command": "pip", "trustedHost": "pypi.org"},
    },
    "xget": {
        "name": "Xget 加速",
        "statusOff": True,
        "enabled": False,
        "tip": "启用并填写 Xget 实例地址后，Xget 的全平台加速规则会合并进配置",
        "setting": {"instanceUrl": "", "cfAccessClientId": "", "cfAccessClientSecret": ""},
    },
    "overwall": {
        "name": "增强功能",
        "enabled": False,  # 默认关闭
        "restartServer": True,  # 首页开关切换后需要重启代理服务才能生效
        "needUnlock": True,  # 需 setting.json 解锁增强模式后才在首页/托盘显示开关
        "server": {},
        "serverDefault": {
            "ow-prod.docmirror.top": {
                "id": 0,  # 自带默认服务器 ID 固定为 0，用户新增服务器依次为 1、2、3...
                "port": 443,
                "path": "X2dvX292ZXJfd2FsbF8",
                "password": "dev_sidecar_is_666",
            },
        },
        # 增强模式命中的域名（core/src/config/index.js 官方默认的子集，字段名保持 targets）
        "targets": {
            "*.github.com": True,
            "*github*.com": True,
            "*.gitbook.io": True,
            "*.nodejs.org": True,
            "*.npmjs.com": True,
            "*.wikimedia.org": True,
            "*.azureedge.net": True,
            "*.cloudfront.net": True,
            "*.bing.com": True,
            "*.docker.com": True,
            "*.fastly.net": True,
            "*.cloudflare.com": True,
            "*.telegram.org": True,
            "*.googleapis.com": True,
            "*.gstatic.com": True,
            "*.jsdelivr.net": True,
            "*.chatgpt.com": False,
            "*.huggingface.co": True,
        },
        "pac": {
            "enabled": True,
            "autoUpdate": True,
            "pacFileUpdateUrl": "https://xget.xi-xu.me/gh/gfwlist/gfwlist/raw/master/gfwlist.txt",
            "pacFileAbsolutePath": None,
            "pacFilePath": "./extra/pac/pac.txt",
        },
    },
    "share": {
        "name": "P2P节点分享",
        "enabled": False,
        "needUnlock": True,  # 需 setting.json 解锁增强模式后才在首页/托盘显示开关
        "tip": "境内节点互连（TLS 1.3 + CONNECT）；出墙仍走 DS 原有加速",
        "setting": {
            "listenHost": "0.0.0.0",
            "listenPort": 0,
            "token": "",
            "name": "",
            "useUpnp": True,
            "peers": [],
        },
    },
    "free_eye": {
        "name": "网络检测",
        "statusOff": True,
        "enabled": False,
        "tip": "运行网络检测来评估当前网络环境",
        "setting": {"testsDir": "checkpoints"},
    },
}

# 服务分组使用的配置分区（core/src/service-group.js 的 SECTIONS 顺序与字段名）
SECTIONS: tuple[dict[str, object], ...] = (
    {"name": "intercepts", "path": ("server", "intercepts"), "label": "拦截", "type": "map"},
    {"name": "preSetIpList", "path": ("server", "preSetIpList"), "label": "预设IP", "type": "map"},
    {"name": "dnsMapping", "path": ("server", "dns", "mapping"), "label": "DNS", "type": "map"},
    {
        "name": "dnsFamilyMapping",
        "path": ("server", "dns", "familyMapping"),
        "label": "DNS族",
        "type": "map",
        "keyPrefix": "_",
    },
    {"name": "echDomains", "path": ("server", "dns", "ech", "domains"), "label": "ECH", "type": "array"},
    {
        "name": "echPreSetIpDomains",
        "path": ("server", "dns", "ech", "preSetIpDomains"),
        "label": "ECH预设IP",
        "type": "array",
    },
    {"name": "nat64Domains", "path": ("server", "dns", "nat64", "domains"), "label": "NAT64", "type": "array"},
    {"name": "whiteList", "path": ("server", "whiteList"), "label": "白名单", "type": "map"},
)

# 增强模式（梯子）的配置分区，单独分区展示（core/src/service-group.js:35）
ENHANCED_SECTIONS: tuple[dict[str, object], ...] = (
    {"name": "overwallTargets", "path": ("plugin", "overwall", "targets"), "label": "增强", "type": "map"},
)

# 未命中注释分组时的默认组名（core/src/service-group.js:39）
DEFAULT_GROUP = "未分组"

# setting.json 文件名（GUI 端 bridge/api/backend.js 的 _getSettingsPath）
SETTING_FILE_NAME = "setting.json"

DEFAULT_CONFIG: dict[str, object] = {
    # setting.json 的增强模式解锁开关默认值（GUI backend.js setting.load 会把 null 归一化为 false）
    "overwall": False,
    "app": {
        "metaInfo": {"id": "internal"},
        "mode": "default",
        "autoStart": {"enabled": False},
        "remoteConfig": {
            "enabled": True,
            "url": OFFICIAL_REMOTE_CONFIG_URL,
            "personalUrl": "",
        },
        "startShowWindow": True,
        "showHideShortcut": "Alt + S",
        "theme": "dark",
        "autoChecked": True,
    },
    "server": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 31181,
        "fakeServerMaxLength": 100,
        "setting": {
            "NODE_TLS_REJECT_UNAUTHORIZED": True,
            "verifySsl": True,
            "allowTls12": False,
            "defaultTimeout": 20000,
            "defaultKeepAliveTimeout": 30000,
            "lowSpeedDelay": 200,
        },
        "intercept": {"enabled": True},
        # 官方拦截规则子集：只保留 github.com 的代表性条目，规则内容做了简化
        "intercepts": {
            "github.com": {
                "^(/[^/]+){2,}/?(\\?.*)?$": {
                    "sni": "baidu.com",
                    "desc": "油猴脚本：高速下载 Git Clone/SSH、Release、Raw、Code(ZIP) 等文件",
                },
                ".*": {"sni": "baidu.com"},
            },
        },
        "preSetIpList": {},
        "whiteList": {
            "*.icloud.com": True,
            "*.lenovo.net": True,
            "localhost": True,
            "127.*.*.*": True,
            "192.168.*.*": True,
            "cn.*": None,
            "192.168.*": None,
        },
        "dns": {
            "mapping": {},
            "providers": {
                "local": {"server": "127.0.0.1"},
                "aliyun": {"server": "223.5.5.5"},
                "cf-DoH": {"server": "https://cloudflare-dns.com/dns-query", "sni": "cf"},
            },
            "ech": {"domains": [], "preSetIpDomains": []},
            "nat64": {"domains": []},
        },
    },
    "proxy": {"enabled": False, "excludeDomesticDomainAllowList": False},
    "plugin": PLUGIN_DEFAULTS,
}


def default_config() -> dict[str, object]:
    """返回内置默认配置的深拷贝，调用方可安全修改。"""
    return copy.deepcopy(DEFAULT_CONFIG)
