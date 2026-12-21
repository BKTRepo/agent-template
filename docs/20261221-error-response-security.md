**错误响应路径反射问题修复说明**

依据 2026 年 12 月 21 日测试报告截图，修复统一异常处理中的请求路径反射。此次在本地后端开发分支完成修改，没有连接报告中的测试服务器，没有使用截图中的登录凭据，也没有修改前端业务代码。

**报告现象与原因**

扫描器在正常接口后拼接额外路径和 HTML 标记，请求实际上未命中业务路由。原统一 404 处理器将 `request.url.path` 原样拼进 `message`。`NotFoundResponse` 又沿用响应基类默认 HTTP 200，因此请求虽然失败，HTTP 状态仍为成功。

报告截图能确认不可信路径被反射到 JSON 消息中，未单独展示浏览器脚本执行证据。本次直接消除反射根因，保留正确 JSON 类型，并补充防内容嗅探响应头，不依赖前端转义或关键字过滤。

**修改内容**

- 路由或显式 HTTP 404 返回固定消息“请求的资源不存在”，不返回路径、查询字符串或异常 detail。
- 404 使用真实 HTTP 404，继续保留原业务码 `400404` 和 `status/message/data/total` 响应结构。
- 相关错误响应保持 `Content-Type: application/json`，增加 `X-Content-Type-Options: nosniff` 和 `Cache-Control: no-store`。
- 同文件中的通用异常处理不再把完整 traceback 放入响应 data。异常细节保留在服务端日志，对外返回固定消息、空 data 及 HTTP 500，原业务码保持不变。
- 不修改全局所有业务响应类的状态约定，不新增报告中不存在的动态路径接口，不改变业务查询参数、登录与权限规则。

修复位置为 `core/exceptions/http_exceptions.py`。新增测试为 `tests/test_error_response_security.py`。

**报告路径覆盖**

| 方法 | 正常接口基路径 | 本地回归方式 |
| --- | --- | --- |
| GET | /skills/catalog/get-applications | 拼接不存在的路径及编码标记 |
| GET | /skills/catalog/get-metadata | 同上 |
| GET | /skills/catalog/list-skills | 同上，并携带查询参数 |
| GET | /skills/classes/get-metadata | 同上 |
| GET | /skills/classes/list | 同上 |
| GET | /skills/developer/get-form-metadata | 同上 |
| GET | /skills/developer/get-knowledge-update-summary | 同上 |
| GET | /skills/developer/list-skills | 同上 |
| POST | /base/auth/userinfo | 拼接不存在的路径及编码标记，提交空 JSON |

上述扫描请求共同落入统一 404 处理，不需要逐个修改业务接口。

**本地验证**

使用项目虚拟环境执行以下命令。

```powershell
.venv/Scripts/python.exe -m unittest tests.test_error_response_security tests.test_cs_account_allowlist -v
```

修复前新增安全测试按预期失败，捕获 HTTP 200 与预期 404/500 不一致。修复后 8 项安全测试及 5 项已有账号白名单/鉴权测试通过，合计 13 项。

安全测试使用正式的 `register_exceptions` 注册函数，以及项目鉴权中间件和请求追踪中间件。对鉴权身份查询使用本地 Mock，不携带真实凭据、不连接业务数据库；已有白名单测试使用内存 SQLite。正常业务分支通过受控路由及真实认证相关测试验证，未进行全部业务接口端到端回归。

验证包括报告中九类接口路径、普通不存在路径、单层及双层 URL 编码、带 HTML 标记的错误 detail、通用异常堆栈不外泄、正常查询和用户信息请求，以及缺少登录凭据时仍被拦截。错误响应的 JSON 类型、状态码、安全头和追踪头均有断言。

完整测试日志保存在工作区 `output/uat-sync-20261221/error-security-before.log` 和 `error-security-after.log`。

**上线复测口径**

部署修改后的后端后，由测试人员使用当前有效的测试身份复扫。对报告中的额外路径请求，应返回 HTTP 404、固定 JSON 消息、安全响应头，响应体不包含请求路径或扫描标记。正常业务接口和鉴权行为需要继续保持。真实扫描是否通过以 UAT 部署后的复测结果为准。

在缺少登录身份时，可能先由鉴权中间件返回认证失败；这不表示请求进入了业务接口。测试时应区分认证拦截和已认证请求的路由 404。

**参考原则**

- [OWASP XSS 防护指南](https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html) 提醒 JSON 响应使用正确的 JSON 内容类型。
- [X-Content-Type-Options](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/X-Content-Type-Options) 说明 `nosniff` 用于限制 MIME 类型嗅探。
