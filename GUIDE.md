# 复现实验

## 1. 在本地自检

在包含 SKILL.md 的根目录运行。Python 3.9 或更新版本即可，不需要 pip 安装依赖。气象观测脚本只返回虚构记录。

```sh
python3 -B tests/test_bench.py -v
python3 assets/weather.py rain
python3 scripts/bench.py assets/research.json
```

第二条命令输出合成日降雨记录 `[0, 2, 5, null, 0, 1, 0]`。其中有三个雨日、一个缺测日，累计降雨量为 8。第三条命令生成三行派发计划，每行包含同题三组提示，不包含 gold。tests/fixture.jsonl 是合成子会话，完整三联由测试临时生成。

## 2. 跑自己的三组实验

需要可用的 DeepSeek Harness、已配置的模型及本地 zstd 命令。脚本读取 dsh v4 的 session.v4.jsonl 或 .zstd 文件。先检查 headless 的模型，默认示例使用 step-5。切换模型请在 spec 副本中同步修改 model，必要时补充 provider 和 reasoningEffort。脚本不会修改本机配置。执行模型可能产生费用。

从根目录开始，在同一个 shell 依次执行。使用独立工作目录，只拷入被测 Skill 和数据工具。计划、真值、输出及协调者日志留在目录外。只读模式不保证隔离其他文件，需要严格防泄漏时请使用独立账号或容器。

```sh
D="$PWD"
W=$(mktemp -d)
mkdir "$W/task"
SPEC="$D/assets/research.json"
cp "$D/assets/weather.md" "$W/task/SKILL.md"
cp "$D/assets/weather.py" "$W/task/weather.py"
python3 "$D/scripts/bench.py" "$SPEC" > "$W/plan"
cd "$W/task"
run_case() {
  sed -n "${1}p" "$W/plan" | dsh headless --json --permission-mode read-only --approval-policy never - > "$W/event-$1"
}
run_case 1
```

核对第一题结束、模型一致、三组互不泄漏和费用预算后，运行余下两题。也可以逐行把 plan 派给三个新的 dsh 协调会话，手动记录父 ID。不要复用会话。

```sh
run_case 2
run_case 3
parent_id() {
  python3 -c 'import json,sys;print(json.loads(open(sys.argv[1]).readline())["sessionId"])' "$W/event-$1"
}
P1=$(parent_id 1)
P2=$(parent_id 2)
P3=$(parent_id 3)
ROOT=$(dirname "$(find "$HOME/.dsh/sessions" -type d -name "$P1" -print -quit)")
python3 "$D/scripts/bench.py" "$SPEC" --root "$ROOT" --skill "$W/task/SKILL.md" \
  --audit "$P1" "$P2" "$P3" --markdown "$W/report.md" > "$W/results.json"
```

ROOT 应是直接包含本次父子会话文件夹的专用目录。若目录布局或事件字段不同，先用夹具适配。报告中的 Token 是逐请求总量，缺项标未知。若重跑，追加 --retry 及独立重试父 ID，原始失败不得替换。未登记的重跑和平台内重试无法独立归集。

## 3. 替换任务

- Quick 模式改用 assets/demo.json 和 assets/settlement.md，无需 weather.py。A、B 不调用工具，C 只读一次 SKILL.md。合成订单例子测的是连同规则知识的整体效果。
- Custom 模式从 assets/research.json 复制出 spec。用 allowed_commands 列出允许的单条命令，保持每题相同的工具权限。每次最多 6 次 bash，加载占一次。允许 dsh 最后一次向 lead 提交答案。审计使用完整命令匹配，不执行日志中的命令。该规则不构成安全沙箱。
- 冻结任务、模型和真值后，按任务指定的排序和类型返回 JSON。顶层每个键为一个检查项，列表按整体精确匹配。若允许数值误差、无序集合或主观评价，需要改 grade 或采用盲审。不要复用公开的示例真值做留出验证。
- 在加载协议中，C 首次调用 bash 执行 cat SKILL.md 并核对正文。read 读到相同正文时记录 loaded=true 和 wrong_loader。工具偏差计 FAIL，提示污染或会话配置混杂计 INVALID。只有已交付答案的收尾重叠可保留。运行结束后再审计，未结束的子任务会记作失败。查不到子日志时标无效。
- 新实验输出含本地会话标识与审计信息，留在私有目录。对外只导出允许公开的字段，去掉路径、ID、命令、原始回答和工具返回。不要提交凭证或未审查的日志。
