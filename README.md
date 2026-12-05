# peatbriq · 泥炭压砖燃料台

**所属领域**：其它垂类  
**子方向**：泥炭·压砖结批与热值检定发运

贯通湿基采掘登记 → 晾晒含水采集 → 压砖机次结批 → 热值检定出证 → 垛码入库 → 发运扣垛吨。

## 技术栈

- FastAPI + SQLite（环境变量 `PEATBRIQ_DB`，默认 `data/peatbriq.db`）
- Vue 3 CDN（顶栏导航）+ 静态多页 + 原生 JS 表单，泥炭褐/苔藓绿英雄区
- Docker 单服务，宿主机端口 **13440**

## 演示账号

| 工号 | 口令 | 角色 |
| --- | --- | --- |
| `briquer` | `peat-demo` | 压砖工长（可写） |
| `briquer2` | `peat-demo` | 压砖副工长（可写，用于争用演示） |
| `viewer` | `peat-demo` | 只读巡察 |

## 一键起（交付）

```bash
cd projects/30-peatbriq
docker compose up -d --build
```

浏览器打开 http://localhost:13440/login.html

## 本机开发 / 测试

```bash
cd projects/30-peatbriq
pip install -r requirements.txt
uvicorn app:app --reload --port 13440
pytest -q
python scripts/loc_count.py
```

## 业务不变量

1. 采掘塘未核清湿吨 → 禁止挂晾晒架次  
2. 晾晒架未收杆 → 禁止接入压砖机次  
3. 机次未结批 → 禁止出具**正式**热值证（影子证可试算）  
4. **机次结批后禁手改压砖配比点**：结批封印与配比点只读快照同事务固化；封印后任何手改在服务端直接失败且不落新版本  
5. 无合格正式热值证 → 禁止垛入库与发运扣吨  
6. 外置氧弹热量计 / 含水快测仪默认为空桩，须联机或手工录入并留痕

> pb_f04 主链路定为甲写法：结批即封印，正式配比栏无批准不得变。争用面「结批配比锁」为结批与手改点共用，同一机次同一时刻仅一名工长可落新版本。

## 后端模块（≥5）

`cut_flow` `dry_flow` `press_batch_flow` `ratio_flow` `calorific_flow` `stack_flow` `ship_flow`  
`calorimeter_stub` `moisture_stub` · `store` `identity` `mutex` `policy` · `peat_rules` `domain_ref`

## 前端视图（≥3）

总览、湿基采掘、晾晒含水、机次结批、压砖配比、热值检定、垛码入库、发运扣垛、外置空桩（9 页）

## 复核夹具与争用演练

```bash
pytest tests/pb_f04_seal_ratio.py tests/pb_f04_mirage_ratio.py tests/pb_f04_race_seal.py -q
python scripts/race_pb_f04_seal.py --rounds 20
```
