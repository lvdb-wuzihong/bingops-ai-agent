# 定时巡检 Deployment 部署说明（容器内 cron）

> 适用形态：**单副本 Deployment + 容器内 supercronic 定时执行 `report`**。
> Jenkins 只负责构建镜像和更新 Deployment；K8s 不再创建 CronJob/Job。
> 若改用 K8s CronJob 形态，请看文末「与 CronJob 形态的取舍」，两种形态不要同时启用。
>
> 相关文件：[Dockerfile](../Dockerfile)、[Dockerfile.scheduler](../Dockerfile.scheduler)、
> [config/inspection.example.yaml](../config/inspection.example.yaml)。

## 1. 组件与职责

| 组件 | 作用 |
|---|---|
| `inspection-agent:scheduler-<tag>` | 常驻容器，入口是 supercronic，按 crontab 定时拉起 `report` |
| ConfigMap `inspection-crontab` | crontab 文件（`data.crontab`），挂到 `/etc/inspection/crontab` |
| ConfigMap `inspection-<scope>` | 该范围的 `inspection.yaml`，挂到 `/app/config/<scope>.yaml` |
| Secret `inspection-agent-env` | 平台 token、飞书目标、LLM Key、OSS 凭据 |
| PVC `inspection-out` | 日报本地产物（`out/<scope>/<日期>/`） |
| Jenkins | 构建/推送镜像、更新 Deployment；不直接执行巡检 |

消息链路：

```text
supercronic（容器内 cron）
  → python -m inspection_agent report --config /app/config/<scope>.yaml
  → pipeline REST 取数（平台 / Prometheus）→ 规则判定 → HTML/OSS
  → 平台 send_feishu_message 推送短摘要
```

## 2. Docker 构建

### 2.1 主镜像（report / bot 共用）

```bash
docker build -t registry.example.com/inspection-agent:1.2.3 .
docker push registry.example.com/inspection-agent:1.2.3
```

主镜像默认入口仍是 `python -m inspection_agent`，供 CronJob、report/bot 使用。

### 2.2 调度镜像（内置 supercronic）

`Dockerfile.scheduler` 是覆盖层，`FROM ${BASE_IMAGE}`，安装 supercronic 后把入口改成
`supercronic -inotify -passthrough-logs /etc/inspection/crontab`。

```bash
docker build -f Dockerfile.scheduler \
  --build-arg BASE_IMAGE=registry.example.com/inspection-agent:1.2.3 \
  -t registry.example.com/inspection-agent:scheduler-1.2.3 .
docker push registry.example.com/inspection-agent:scheduler-1.2.3
```

本地验证（不推镜像）：

```bash
docker build -t inspection-agent:latest .
docker build -f Dockerfile.scheduler -t inspection-agent:scheduler .
```

### 2.3 内网与多架构

- supercronic 默认从 GitHub 下载 v0.2.51 并做 SHA1 校验；内网构建可换下载源：

  ```bash
  docker build -f Dockerfile.scheduler \
    --build-arg BASE_IMAGE=registry.example.com/inspection-agent:1.2.3 \
    --build-arg SUPERCRONIC_BASE_URL=https://mirror.example.com/supercronic/releases/download \
    -t registry.example.com/inspection-agent:scheduler-1.2.3 .
  ```

- 多架构：BuildKit 会自动注入 `TARGETARCH`；旧版经典构建器在 arm64 上需显式加
  `--build-arg TARGETARCH=arm64`。

## 3. 配置

### 3.1 Secret

凭据不要写进 ConfigMap 或 values。用环境文件创建 Secret（文件不入库）：

```bash
cat > inspection.env <<'EOF'
BINGOPS_AGENT_TOKEN=...
FEISHU_REPORT_CHAT_ID=...
LLM_API_KEY=...
OSS_ENDPOINT=...
OSS_PUBLIC_ENDPOINT=...          # 可选：签名 URL 用公网 endpoint（不填则沿用 OSS_ENDPOINT）
OSS_BUCKET=...
OSS_ACCESS_KEY_ID=...
OSS_ACCESS_KEY_SECRET=...
EOF

kubectl -n inspection create secret generic inspection-agent-env \
  --from-env-file=inspection.env
```

按需裁剪：`llm.enabled=false` 时可不给 `LLM_API_KEY`；`oss.enabled=false` 时可不给 OSS 变量。

> `*_env` 字段只填变量名，不能填密钥值。若误把 AK/SK 填进这些字段，旧版本会把它们
> 当变量名拼进错误日志；当前版本错误信息只输出字段角色（endpoint/bucket/access_key_id/
> access_key_secret），不再回显配置值，并在加载配置时对“不像变量名”的字段给出不含值的警告。
> 密钥一旦进入过日志，应视为已泄露：立即轮换 AK/SK，并清理日志与配置/ConfigMap/Git 中的值。

### 3.2 巡检配置 ConfigMap（每个范围一份）

以 `config/inspection.example.yaml` 为底稿复制，仅改范围相关字段（`team-a` 换成平台 CMDB 的真实团队名）。**不要**只写下面这几段，
其余 `checks` / `thresholds` / `prom_queries` / `platform` / `external` 等必须完整保留。

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: inspection-team-a
  namespace: inspection
data:
  inspection.yaml: |
    # 以 config/inspection.example.yaml 为底稿，下面只列差异项
    teams: [team-a]

    schedule:
      cron: "0 10 * * *"        # 仅文档参考，实际触发由 crontab 决定
      timezone: Asia/Shanghai

    output:
      out_dir: out/team-a       # 多范围必须不同，否则同一天产物互相覆盖

    oss:
      enabled: true
      endpoint_env: OSS_ENDPOINT            # 上传用（内网）
      public_endpoint_env: OSS_PUBLIC_ENDPOINT  # 飞书签名链接用（公网）
      object_prefix: inspection-report/team-a/   # 多范围必须不同

    bot:
      enabled: false            # scheduler 不提供聊天服务

    llm:
      enabled: true             # 日报叙事；false = P0 模板

    mcp_servers:
      bingops:                  # 日报短摘要出站仍然需要（与 bot.enabled 无关）
        url: http://bingops-platform:8000/mcp/
      # prometheus / gitlab 是 bot 工具，scheduler 可省略
```

要点：

- `output.out_dir` 和 `oss.object_prefix` **按范围唯一**，否则同一天会互相覆盖。
- `bot.enabled: false` 只关闭 bot HTTP 入口，不影响日报生成与飞书推送。
- 飞书日报出站依赖 `mcp_servers.bingops`，不是 `bot.enabled`；平台侧写开关需要打开。
- `platform.base_url`、`external.prometheus` 必须是**集群内可达地址**（这是 Job/Pod 必须跑在集群内的原因）。

### 3.3 crontab ConfigMap

`data` 的 key 必须是 `crontab`，因为镜像默认 CMD 是 `/etc/inspection/crontab`。

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: inspection-crontab
  namespace: inspection
data:
  crontab: |
    CRON_TZ=Asia/Shanghai

    # 每日 10:00，统计前一自然日
    0 10 * * * cd /app && timeout 900 python -m inspection_agent report --config /app/config/team-a.yaml

    # 每日 10:05
    5 10 * * * cd /app && timeout 900 python -m inspection_agent report --config /app/config/team-b.yaml

    # 周报：每周一 10:10（近 7 天 vs 前 7 天，读 out/<日期>/anomalies.json）
    10 10 * * 1 cd /app && timeout 300 python -m inspection_agent digest --config /app/config/team-a.yaml --period week

    # 月报：每月 1 日 10:20（近 30 天 vs 前 30 天）
    20 10 1 * * cd /app && timeout 300 python -m inspection_agent digest --config /app/config/team-a.yaml --period month
```

说明：

- `CRON_TZ=Asia/Shanghai` 与镜像 `TZ` 一致；supercronic 以该时区解释 crontab。
- `timeout 900` 是必要的安全阀：supercronic 会等待上一个任务结束再调度同一个任务；
  没有超时，某次 report 卡死会把后续任务一直堵住。`900s` 大于 report 全局 deadline（默认 300s）。
- 周报/月报不是重新取数：`digest` 优先读同一 `output.out_dir` 下的每日 `anomalies.json`，
  本地不存在时自动读 OSS `object_prefix/<日期>/anomalies.json`；因此**没有 out PVC 的单副本部署也可以**，
  前提是 `oss.enabled: true` 且日报每次都成功上传 `anomalies.json`。
- 周报/月报 HTML 生成后会上传 OSS `object_prefix/digests/`，命令输出会打印签名 URL；本地文件只是临时产物。
- 保留周期：周报建议至少 14 天、月报至少 60 天的 OSS 日报对象；OSS 生命周期策略不要早于这个窗口删除。
- 需要补跑某天时，不要改日常 crontab；用第 6.4 节的一次性 Job 传 `--date`。
- `-inotify` 已启用：ConfigMap 更新 crontab 后 supercronic 会自动 reload。
  **不要用 `subPath` 挂载 crontab**，`subPath` 的文件不会同步更新。

应用：

```bash
kubectl -n inspection apply -f inspection-crontab.yaml
kubectl -n inspection apply -f inspection-team-a.yaml
kubectl -n inspection apply -f inspection-team-b.yaml
```

## 4. Deployment

```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: inspection-out
  namespace: inspection
spec:
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 1Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inspection-scheduler
  namespace: inspection
  labels: { app: inspection-scheduler }
spec:
  replicas: 1                     # 单副本：每个副本都会独立跑同一份 crontab
  strategy:
    type: Recreate                # 避免滚动更新时新旧 Pod 同时跑 cron
  selector:
    matchLabels: { app: inspection-scheduler }
  template:
    metadata:
      labels: { app: inspection-scheduler }
    spec:
      terminationGracePeriodSeconds: 600   # > report deadline，让运行中的日报跑完
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        fsGroup: 10001             # 让 PVC 对 appuser 可写
      containers:
        - name: scheduler
          image: registry.example.com/inspection-agent:scheduler-1.2.3
          imagePullPolicy: IfNotPresent
          envFrom:
            - secretRef: { name: inspection-agent-env }
          resources:
            requests: { cpu: 100m, memory: 256Mi }
            limits:   { cpu: "1", memory: 1Gi }
          volumeMounts:
            - { name: crontab, mountPath: /etc/inspection, readOnly: true }
            - { name: configs, mountPath: /app/config, readOnly: true }
            - { name: out, mountPath: /app/out }
          securityContext:
            allowPrivilegeEscalation: false
      # imagePullSecrets:
      #   - name: registry-pull-secret
      volumes:
        - name: crontab
          configMap: { name: inspection-crontab }
        - name: configs
          projected:
            sources:
              - configMap:
                  name: inspection-team-a
                  items: [{ key: inspection.yaml, path: team-a.yaml }]
              - configMap:
                  name: inspection-team-b
                  items: [{ key: inspection.yaml, path: team-b.yaml }]
        - name: out
          persistentVolumeClaim: { claimName: inspection-out }
```

关键点：

- `replicas: 1`，不要 HPA；副本数 >1 会重复巡检、重复推送。
- `strategy: Recreate`：单副本 + `RollingUpdate` 会短暂出现两个 supercronic。
- `terminationGracePeriodSeconds: 600`：supercronic 收到 SIGTERM 会等待运行中的任务；
  默认 30s 不够，report 的 `query.report_deadline_sec` 默认 300s。
- `fsGroup: 10001`：镜像内是 `appuser`（uid 10001），PVC 默认 root 属主会写不进去；
  NFS 等不支持 fsGroup 的存储需提前处理目录权限。
- 没有进程级健康检查：supercronic 是长期运行的父进程，容器退出会被 Deployment 拉起；
  单次 report 失败不会让容器异常，需要日志/指标告警（见 6.2）。

应用：

```bash
kubectl -n inspection apply -f inspection-scheduler.yaml
kubectl -n inspection get deploy,pod -l app=inspection-scheduler
```

## 5. Jenkins 发布

Jenkins 只做两件事：构建/推送镜像、更新 Deployment。不要用 Jenkins 每次
`helm upgrade` 或 `kubectl create job` 来「触发巡检」；定时由容器内 supercronic 负责。

```groovy
pipeline {
  agent { label 'docker' }
  environment {
    REGISTRY = 'registry.example.com/inspection-agent'
    TAG      = 'scheduler-1.2.3'
    NAMESPACE = 'inspection'
    KUBECONFIG = credentials('k8s-inspection-kubeconfig')
  }
  stages {
    stage('build & push') {
      steps {
        sh '''
          set -euo pipefail
          docker build -t "$REGISTRY:${TAG#scheduler-}" .
          docker build -f Dockerfile.scheduler \
            --build-arg BASE_IMAGE="$REGISTRY:${TAG#scheduler-}" \
            -t "$REGISTRY:$TAG" .
          docker push "$REGISTRY:${TAG#scheduler-}"
          docker push "$REGISTRY:$TAG"
        '''
      }
    }
    stage('rollout') {
      steps {
        sh '''
          set -euo pipefail
          kubectl -n "$NAMESPACE" set image deployment/inspection-scheduler \
            scheduler="$REGISTRY:$TAG"
          kubectl -n "$NAMESPACE" rollout status deployment/inspection-scheduler --timeout=300s
        '''
      }
    }
  }
  post {
    failure {
      sh 'kubectl -n inspection rollout undo deployment/inspection-scheduler || true'
    }
  }
}
```

更新策略：

| 变更 | 操作 |
|---|---|
| 镜像 | `kubectl set image` + `rollout status`（Jenkins 已做） |
| crontab ConfigMap | `kubectl apply`，`-inotify` 自动 reload，无需重启 |
| 巡检 config ConfigMap | `kubectl apply`，下一次任务读取新文件，无需重启 |
| Secret（token / LLM / OSS） | `kubectl apply/create` 后 **`kubectl rollout restart deployment/inspection-scheduler`** |
| Deployment 结构（volume/资源） | `kubectl apply -f inspection-scheduler.yaml` |

Secret 是 `envFrom` 注入的，环境变量只在 Pod 启动时读取；不重启的话，supercronic 拉起的子进程
仍然继承旧环境。

## 6. 验证与运维

### 6.1 首次验证

```bash
# 1) 看 Pod 是否 Running
kubectl -n inspection get pod -l app=inspection-scheduler

# 2) 看 supercronic 是否读到 crontab
kubectl -n inspection logs deploy/inspection-scheduler --tail=50

# 3) 校验 crontab 语法（不执行）
kubectl -n inspection exec deploy/inspection-scheduler -- \
  supercronic -test /etc/inspection/crontab

# 4) 手动跑一次（dry-run：不推飞书、不上传 OSS）
kubectl -n inspection exec deploy/inspection-scheduler -- \
  python -m inspection_agent report --config /app/config/team-a.yaml --dry-run
```

### 6.2 日志与告警

- 日志：`kubectl logs deploy/inspection-scheduler --since=24h`；生产接 Loki/ELK。
  至少对 `job failed`、`level=error` 做告警。
- 单次 report 失败不会改变 Pod 状态，**必须有「24 小时没有成功日报」的死信告警**，
  否则失败是静默的。
- 可选指标：给 supercronic 加 `-prometheus-listen-address=0.0.0.0:9090`（需在 Deployment
  覆盖 `command`/`args` 并暴露端口），接 PodMonitor/ServiceMonitor 做失败与漏跑告警。

### 6.3 配置/Secret 更新

```bash
kubectl -n inspection apply -f inspection-crontab.yaml       # 自动 reload
kubectl -n inspection apply -f inspection-team-a.yaml        # 下次任务生效（kubelet 同步约 1 分钟内）
kubectl -n inspection rollout restart deployment/inspection-scheduler  # Secret 变更后
```

### 6.4 补跑某一天

用 **runtime 主镜像**（不是 scheduler 镜像）创建一次性 Job，传 `--date`：

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  generateName: inspection-report-team-a-backfill-
  namespace: inspection
spec:
  ttlSecondsAfterFinished: 86400
  backoffLimit: 1
  template:
    spec:
      restartPolicy: Never
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        fsGroup: 10001          # emptyDir 对 appuser 可写
      containers:
        - name: report
          image: registry.example.com/inspection-agent:1.2.3
          args:
            - report
            - --config
            - /app/config/team-a.yaml
            - --date
            - "2026-11-25"
          envFrom:
            - secretRef: { name: inspection-agent-env }
          volumeMounts:
            - { name: configs, mountPath: /app/config, readOnly: true }
            - { name: out, mountPath: /app/out }
      volumes:
        - name: configs
          projected:
            sources:
              - configMap:
                  name: inspection-team-a
                  items: [{ key: inspection.yaml, path: team-a.yaml }]
        - name: out
          emptyDir: {}
```

注意：scheduler 镜像的入口是 supercronic，不能拿它跑一次性 `report`；补跑用主镜像。
补跑 Job 不要和 Deployment 共用 RWO PVC：这里用 `emptyDir`，产物以 OSS/飞书消息为准；
需要本地留存就换 RWX PVC 或独立 PVC。

## 7. 注意事项

1. **不要扩副本、不要 HPA**：每个副本独立跑同一 crontab，`replicas: 2` = 双份巡检。
2. **不要和 CronJob 同时启用**：本方案由容器内 cron 调度；如果再建 CronJob 会重复执行。
3. **错过不补跑**：Pod 在 10:00 恰好重启/节点故障就错过本次；用 6.4 的 Job 补跑。
4. **输出隔离**：每个 scope 的 `output.out_dir` 与 `oss.object_prefix` 必须不同。
5. **crontab 更新**：目录挂载 + `-inotify`；不要用 `subPath`。
6. **Secret 更新**：`envFrom` 不热更新，必须 rollout restart。
7. **时区**：镜像 `TZ=Asia/Shanghai`、crontab `CRON_TZ=Asia/Shanghai`、config
   `schedule.timezone` 三处一致。
8. **超时**：crontab 命令用 `timeout 900` 包一层，防止单次卡死堵住后续任务。

## 8. 与 CronJob 形态的取舍

| 维度 | 容器内 cron（本文） | K8s CronJob |
|---|---|---|
| 调度可靠性 | 依赖 Pod 存活，错过不补 | CronJob 控制器调度，可配 `startingDeadlineSeconds` |
| 运行可观测 | 只有容器日志，无 Job 状态 | Job Complete/Failed 状态、事件、重试 |
| 配置新鲜度 | ConfigMap 热更新 + crontab reload | 每次新 Pod，天然最新 |
| 部署复杂度 | 一个 Deployment + 两个 ConfigMap | 每个范围一个 CronJob + ConfigMap |
| 适合场景 | 不想引入 CronJob/Job 管理，接受日志告警 | 生产定时、需要失败状态与审计 |

如果后续想切 CronJob：把本文的 Deployment 删掉，按「suspend CronJob + `kubectl create job`
或直接 `suspend: false`」方式部署；把 crontab 命令里的 `python -m inspection_agent report ...`
部分复用为 Job 容器的 `args` 即可。
