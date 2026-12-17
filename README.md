# 每日论文雷达

用 GitHub Actions 检索公开的 arXiv 论文元数据，输出中文分类索引，按需向**企业微信内部群的群机器人**发送日报。无需额外模型 API、数据库或常驻服务器。

## 归档结构

- `papers/embodied-ai/`：机器人与具身智能
- `papers/embedded-edge/`：嵌入式与边缘计算
- `papers/llm/`：大模型
- `papers/multimodal-vision/`：多模态与视觉
- `papers/ai-infrastructure/`：AI 基础设施
- `papers/chips-hardware/`：芯片与硬件
- `papers/interdisciplinary/`：跨学科前沿
- `digest/YYYY-MM-DD.md`：当天计数与分类链接
- `topics.json`：可编辑的 arXiv 学科和中文主题词组；按同类目录和交叉索引分类
- `archive-state.json`：首次成功后由流程生成的去重索引；不要随意删除

每天约 **北京时间 08:20**（UTC 00:20）启动，实际以 GitHub Actions 调度为准。按 arXiv 编号去重（不同修订版不重发），每篇只有一个主条目；其他分类列交叉索引。综述/教程按标题标记，群里每个方向先展示一篇，优先综述；有余量再补研究论文，全群消息最多十条选读，标题保留原文。只记录公开元数据，不上传摘要原文、全文或个人信息。只覆盖 arXiv，不等同于覆盖 IEEE/ACM 或全部会议；预印本不代表已同行评审。首跑默认回看 7 天；常态滚动回看，补收近期漏报，最长回补 30 天。来源错误会中止，不会伪报“没有新论文”。

## 启用

1. 把此项目文件（包含隐藏目录 `.github`）提交到仓库默认分支。可以是公开仓库，但不要把群机器人链接、密钥写入代码、Issue 或聊天。
2. 在企业微信群中添加群机器人。将完整 Webhook 地址**自行**存入 GitHub 仓库的 **Settings → Secrets and variables → Actions → New repository secret**，名称为 `WECHAT_BOT_WEBHOOK`。未设置时仍会归档，但不推送。
3. 打开 **Actions → Daily Paper Radar → Run workflow**，选默认分支运行，检查归档提交和推送步骤。正常定时在归档成功推到 GitHub 后才发群消息。
4. 若归档已提交但机器人推送失败，修复 Secret 后手动运行并勾选 `resend`；已经推送的日报会重复，请只在需要补发**当天**时使用。为避免重复，普通手动运行不重发未变化的归档。

可选：有分支保护的仓库要允许专用工作流更新目标分支，或为归档建立独立的部署分支设计。Actions 自动化令牌仅在此工作流显式申请仓库内容写入。

## 本地验证（Python 3.11+）

```sh
python3 -m unittest discover -s tests -v
python3 radar.py archive --root /tmp/radar-test --lookback 1
python3 radar.py notify --root /tmp/radar-test --day YYYY-MM-DD --dry-run
```

参考：[arXiv API](https://info.arxiv.org/help/api/index.html) · [GitHub Actions 定时与权限](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax) · [腾讯云：企业微信群机器人 Webhook](https://cloud.tencent.cn/document/product/1759/128391)

