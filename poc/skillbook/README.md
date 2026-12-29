# Skillbook과 confidence 기반 routing

전문가가 임의로 뽑힌 일부 항목(train)에 라벨을 달면, 그 라벨로 markdown Skillbook을 만들고, Skillbook을 넣은 LLM 라벨러의 confidence로 나머지 라벨 중 사람이 볼 것만 골라 보내는 실험 코드입니다. 콘솔(`frontend/`, `backend/`)과는 별도로 돌고, 결과는 `runs/`에 쌓입니다.

이 폴더에는 코드와 테스트만 있습니다. 데이터, 실행 결과, 캐시, 모델 설정은 저장소에 넣지 않습니다(`.gitignore`).

## 흐름

```
train 항목 + 전문가 라벨
   │  Skillbook 생성: 편집 → 다시 라벨링해 점수가 오르면 채택 → 아니면 수리 1회 (2라운드)
   ▼
markdown Skillbook ("# Annotation guide" 절)
   │
   ▼
라벨러 3개: 1단계 라벨  ─▶  2단계 confidence (1–10 등급 정의 + 과제 메모)
   │
   ▼
routing: 등급·만장일치·logprob·검증 모델 동의로 규칙을 만들고, train에서 τ를 정해 test를 한 번 채점
```

- 누출률: AI가 맡은 라벨 중 틀린 비율
- miss: 틀렸는데 AI가 맡은 라벨 ÷ 전체 라벨 (2×2 표의 빨간 칸). 방법마다 train에서 miss < 1%가 되는 τ를 고르고, 그중 train 누출률(95% 상한)이 가장 낮은 방법을 선택합니다.

## 구성

| 파일 | 내용 |
|---|---|
| `sb/common.py` | 경로, 과제 목록(`tasks.local.json`), 라벨러·생성 모델 설정(`models.local.json`) |
| `sb/llm.py` | API 호출, 디스크 캐시, 예산 상한(`SB_BUDGET_USD`) |
| `sb/render.py`, `sb/labels.py` | 라벨링 프롬프트, 응답 해석, 정답과 지표 |
| `sb/mdbook.py`, `sb/mdcase.py`, `sb/mdnotes.py` | markdown Skillbook 읽기, 규칙별 케이스 스터디, 과제 메모 생성 |
| `sb/confx.py`, `sb/confidence.py`, `sb/confan.py`, `sb/confre.py` | 2단계 confidence 조건과 파싱, logprob confidence, 채점과 재분석 |
| `sb/multi.py`, `sb/multi10.py` | 라벨러 3개의 1–5 / 1–10 confidence와 "모두 최고 등급" 규칙 |
| `sb/e1.py` | 저장된 결과 재분석: 라벨 종류별 누출률, 세 모델이 같은 오답을 내는 비율, 결합 규칙, 신호별 AUROC |
| `sb/e2.py`, `sb/e2_score.py` | 로컬 검증 모델(문장이 문서로 뒷받침되는가)을 두 번째 의견으로 넣기 |
| `sb/select_miss.py` | miss 기준의 방법 선택(과제별, 데이터셋 합산) |
| `sb/ext.py`, `sb/ext_book.py` | 평가자별 라벨이 공개된 데이터셋으로 같은 파이프라인 실행, 그 데이터셋의 Skillbook 생성 |
| `sb/generalize.py` | 한 데이터셋에서 고른 규칙이 다른 데이터셋에도 통하는지: 데이터셋 간 전이, 한 데이터셋 빼고 고르기, 튜닝 없는 고정 규칙, 등급별 오류율 |
| `sb/cand.py` | 후보 라벨러 하나를 기존 라벨러 옆에 두고 비교: 시험 호출(reasoning off 확인), train에서 조합 비교, 고정한 조합(주 라벨러 + 후보, 둘 다 10)의 2×2 |
| `sb/staged.py` | 사람에게 보낸 항목을 한 명씩 순서대로 검증할 때 필요한 사람 라벨 수와 최종 오답: 과반이 정해지면 중단, 두 라벨러의 confidence가 높고 첫 사람이 AI와 같으면 한 명에서 중단. τ는 모든 데이터셋에 공통으로 train에서 고른다. 사람 라벨이 여러 명인 데이터셋만 |
| `sb/hfc.py` | HealthFC(건강 주장 판정): 기사 단위 분할(seed 50, 라운드 5개 × 80, holdout 300), 라벨·우호·반대·심판 프롬프트, 답변 해석. 전문가 설명은 정답을 말하므로 라벨링 입력에 넣지 않는다 |
| `sb/debate.py` | AI가 맡을 라벨을 고르는 두 방식 비교: 우호·반대 토론 뒤 심판의 재판정, 세 라벨러의 라벨과 이유 합치. 대조군은 토론 없는 재판정. 실행마다 비용 상한을 둔다 |
| `sb/hfc_book.py` | HealthFC에서 Playbook이 정확도를 올리는지: seed·라운드 1–2(210건)로 만들고 라운드 3–5(240건)에서 있을 때와 없을 때를 비교. 생성 절차와 프롬프트는 `sb/ext_book.py`와 같다 |
| `sb/grow.py` | HealthFC에서 Playbook이 라운드마다 좋아지는지: 라운드 80건 중 전문가 30건 검토로 갱신. 라벨+이유 합치로 고른 30건, 무작위 30건, 갱신 없음을 순서를 바꿔 두 번 비교하고, 학습이 끝난 뒤 holdout 300건으로 측정 |
| `sb/decide.py` | decision model(선택지별 확률을 한 번에 내는 모델)로 AI 라벨을 다시 확인: 선택지 순서를 뒤집어 두 번 묻고 평균, 라벨+이유 합치에 더했을 때의 효과 |
| `sb/decide_ext.py` | 같은 decision model 확인이 FRANK·LFQA에서도 통하는지: HealthFC에서 정한 확률 기준을 바꾸지 않고 적용, 저장된 세 라벨러의 답을 재사용 |
| `sb/cumulate.py` | 프로젝트별 Playbook과 누적 Playbook 비교: 세 프로젝트를 순서를 바꿔 가며 세 라운드씩 배우고 출발점·속도·도착점·유지를 잼 |
| `sb/similar.py` | 비슷한 프로젝트가 이어질 때 누적이 도움이 되는지: 건강 주장을 판정하는 HealthFC와 PubHealth를 두 방향으로 이어 `sb/cumulate.py`와 같은 절차로 비교 |
| `sb/lineage.py` | 전문가와 판정 기준이 이어지는 프로젝트(FakeHealth의 건강 뉴스 → 보도자료)를 비교하기 전의 사전 확인: 보도자료 20건으로 만든 Playbook이 처음 보는 80건에서 점수를 올릴 여지가 있는지, 관련 없는 규칙을 넣었을 때와 함께 확인. 전문가의 라벨·이유·이름·점수는 라벨링 입력에 넣지 않는다 |
| `sb/lineage_start.py` | lineage 비교의 1단계(출발점): 보도자료의 새 라벨이 없을 때, 앞 프로젝트에서 이어받은 Playbook이 보도자료 250건의 점수를 올리는지 비교. 앞 프로젝트는 같은 전문가의 뉴스(같은 기준, 다른 기준), HealthFC, TTCW |
| `sb/lineage_speed.py` | lineage 비교의 2단계(속도): 1단계의 뉴스 Playbook과 빈 Playbook이 같은 보도자료 10건, 20건을 배운 뒤에도 차이가 남는지 비교. 이어받은 규칙을 고치고, 지우고, 합칠 수 있게 한다. 평가는 1단계와 같은 250건 |
| `sb/principles.py` | 규칙을 라벨 이름이 없는 공통 원칙으로 바꿔 다음 프로젝트에 넘겼을 때 출발점이 오르는지: HealthFC와 PubHealth의 Playbook을 서로 상대 데이터의 학습용 항목에서 비교 |
| `sb/inherit.py` | 다른 task의 Playbook을 이어받으면 시작할 때 필요한 전문가 라벨이 줄어드는지: 데이터셋 A의 세 task에서 miss 1%를 지키는 데 필요한 전문가 라벨의 비율을 비교 |
| `sb/medcalc.py` | 정답이 수치인 전문가 과제에서 지식이 쌓이는지: MedCalc-Bench Verified에서 Playbook 없음, 계산기 설명서, 일반 규칙만, 일반 원칙 + 계산기 지식 + edge case를 비교 |
| `sb/medcalc_main.py` | 위 과제의 본실험: 쓰지 않은 시험용 400건에서 Playbook을 두 번 만들어 재고, 배운 예외가 다시 나올 때 edge case가 도움이 되는지, 설명서에 더해도 나아지는지 비교 |
| `sb/headroom.py` | 다음 과제 고르기: 설명서를 줘도 전문가와 답이 갈리는지, 의료 점수 계산기 8종과 MEDEC(임상 기록의 틀린 문장 찾기)의 학습용 항목으로 확인 |
| `sb/beans.py` | 첫 이미지 데이터: Beans 사진의 병을 구분하는지, 공개된 병 설명이 도움이 되는지, Playbook으로 오를 여지가 있는지 학습용 사진으로 확인 |
| `sb/beans_grow.py` | Beans 사진의 성장 실험: 공개된 병 설명을 가진 에이전트가 전문가 라벨에서 더 배우는지, 조건이 맞는 사진에서 edge case가 도움이 되는지, 앞 프로젝트의 Playbook을 이어받으면 나은지 비교 |
| `sb/beans_route.py` | Beans 사진에서 AI가 맡는 비율: miss 1% 미만을 지키며 전문가 없이 맡는 사진이 Playbook으로 늘어나는지, 관련 없는 규칙을 넣었을 때와도 비교 |
| `sb/speech.py` | 첫 오디오 데이터: speechocean762에서 잘못 낸 소리를 듣고 찾는지, 공개된 연구 결과가 도움이 되는지, Playbook으로 오를 여지가 있는지 확인. 같은 단어를 맞게 읽은 녹음과 짝지어 묻는다 |
| `sb/speech_grow.py` | 첫 오디오 데이터의 성장 실험: 잘못 낸 소리를 전문가의 표시로 배운 Playbook이 처음 듣는 화자에게도 통하는지, 관련 없는 규칙보다 나은지, edge case와 누적이 도움이 되는지 비교 (진행 방식은 `beans_grow.py`와 공유) |
| `sb/endoscapes.py` | 수술 영상 프레임의 사전 확인: Endoscapes-CVS201에서 안전 기준의 충족 여부를 구분하는지, 공개된 체크리스트가 도움이 되는지, Playbook으로 오를 여지가 있는지, 관련 없는 규칙을 더해도 낮아지지 않는지 확인 |
| `sb/huqin.py` | 후친 연주 클립의 사전 확인: CCOM-HuQin에서 주법 10종을 구분하는지, 소리·스펙트로그램·소리와 영상 프레임 중 무엇을 줄 때 나은지 고른 뒤 새 클립에서 판정. 클립 길이만 알려 준 경우, 관련 없는 규칙을 더한 경우와도 비교 (프레임 추출은 `sb/frames.swift`, macOS 필요) |
| `sb/huqin_grow.py` | 후친 연주 클립의 성장 실험: 공개된 주법 설명을 가진 에이전트가 전문가 라벨에서 더 배우는지, 처음 듣는 연주자 3명의 클립에서 비교. 생성 모델은 소리 대신 스펙트로그램을 보고 규칙을 쓴다 (진행 방식은 `beans_grow.py`와 공유) |
| `sb/sapsucker.py` | 새소리의 사전 확인: Sapsucker Woods에서 전문가가 상자로 표시한 소리가 10종 중 어느 새인지 구분하는지, 소리·Spectrogram·둘 다 중 무엇을 줄 때 나은지 고른 뒤 다른 녹음에서 판정. 상자의 시간과 높이만 알려 준 경우, 관련 없는 규칙을 더한 경우, 헷갈린 두 종을 나란히 준 경우와도 비교 (macOS 필요) |
| `sb/screen.py` | 비교에 쓸 후보 데이터(PubHealth, FaithBench, TTCW)에서 Playbook으로 오를 여지가 있는지 확인: 데이터마다 Playbook을 두 번 만들어 평균 |
| `sb/projects.py` | 프로젝트별·누적 Playbook 비교의 준비: 규칙 수정을 하나씩 따로 받아들이기, LFQA·AnnoMI에서 Playbook으로 오를 여지가 있는지 확인 |
| `tests/` | 위 코드의 단위 테스트(API 호출 없음) |

## 준비

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp models.example.json models.local.json      # 라벨러 3개, 생성 모델, 검증 모델 체크포인트를 채운다
cp tasks.example.json tasks.local.json        # 데이터셋 A(근거 판정 a1–a3), B(1–5 평점 b1–b4)의 실제 이름과 폴더를 채운다
```

- API 키는 저장소 루트의 `environment/.env`에 있는 `OPENROUTER_KEY`를 실행 스크립트가 읽습니다.
- 검증 모델은 따로 가상환경을 씁니다: `python3 -m venv .venv-e2 && .venv-e2/bin/pip install -r requirements-checker.txt`
- 공개 데이터셋 원본은 `ext_data/raw/`에 내려받습니다. FRANK(사람 주석 문장 파일과 기사), LFQA-Verification(주석 파일과 근거 문서), SummEval(aligned 주석 파일, 기사 원문은 같은 id의 공개 사본), HelpSteer2(disagreements 파일)입니다.

## 실행

```
./run_ext_env.sh prep                                   # 원본 → 호출 단위, train 20% / test 80%
PYTHONPATH=. .venv/bin/python -m sb.ext_book            # Skillbook 생성 (train만)
./run_ext_env.sh --cond S label --split train           # Skillbook을 넣은 라벨
./run_ext_env.sh --cond S notes                         # 과제 메모 (한 번 만들고 고정)
./run_ext_env.sh --cond S conf --split train            # 2단계 confidence
./run_ext_env.sh --cond S label --split test
./run_ext_env.sh --cond S conf --split test
PYTHONPATH=. .venv/bin/python -m sb.ext --cond S analyze   # API 호출 없음
PYTHONPATH=. .venv/bin/python -m sb.generalize            # 데이터셋 간 일반화 확인 (API 호출 없음)
```

후보 라벨러는 `models.local.json`의 `candidates`에 넣습니다. `labelers`에 넣지 않으므로 기존 라벨러 3개의 결과는 바뀌지 않습니다.

```
./run_cand_env.sh probe <key>                             # 시험 호출 (유료, 소량)
./run_cand_env.sh run <key> --split train
PYTHONPATH=. .venv/bin/python -m sb.cand compare <key>    # train에서 조합 비교 (API 호출 없음)
./run_cand_env.sh run <key> --split test                  # 조합을 정한 뒤에만
PYTHONPATH=. .venv/bin/python -m sb.cand final <key>      # 고정한 조합의 2×2 (API 호출 없음)
PYTHONPATH=. .venv/bin/python -m sb.staged <key>          # 순차 검증에 필요한 사람 라벨 수 (API 호출 없음)
```

토론의 심판은 `models.local.json`의 `judge`에 넣습니다. 없으면 `candidates`의 첫 모델을 씁니다. 데이터는 `ext_data/raw/healthfc/Datensatz.csv`에 두며 저장소에는 올리지 않습니다.

```bash
./run_debate_env.sh split                                 # 분할 크기와 라벨 수 (API 호출 없음)
./run_debate_env.sh probe --n 30 --cap 0.05               # 시험 호출 (유료, seed 항목만)
./run_debate_env.sh rounds --cap 0.6                      # 라운드용 400건 비교 (유료, 끊겨도 이어서 실행)
./run_debate_env.sh report                                # 네 라운드에서 고른 기준을 남은 라운드에 적용 (API 호출 없음)
./run_debate_env.sh book build --cap 0.6                  # Playbook 생성 (유료)
./run_debate_env.sh book test --cap 0.6                   # 처음 보는 240건 라벨 (유료, 상한은 build와 합산)
./run_debate_env.sh book report                           # 정확도 변화와 라벨+이유 합치 비교 (API 호출 없음)
./run_debate_env.sh grow run --cap 5                      # 성장 실험 (유료, 끊겨도 이어서 실행)
./run_debate_env.sh grow report                           # holdout 정확도와 맡는 양 (API 호출 없음)
./run_debate_env.sh decide run --cap 0.4                  # decision model 확률 (유료, `models.local.json`의 `decision`)
./run_debate_env.sh decide report                         # 라운드 항목에서 비교 (API 호출 없음)
./run_debate_env.sh decide confirm --cap 0.7              # 고정한 기준을 holdout에 한 번 적용 (유료)
./run_debate_env.sh transfer run --cap 0.3                # FRANK·LFQA train의 decision model 확률 (유료)
./run_debate_env.sh transfer report                       # 현재 규칙, 1–10 점수와 비교 (API 호출 없음)
./run_debate_env.sh prep run --cap 1.5                    # 규칙 하나씩 받아들이기, LFQA·AnnoMI 상승 폭 확인 (유료, ext_data/raw/annomi/AnnoMI-full.csv 필요)
./run_debate_env.sh book noexpl --cap 0.5                 # 전문가 설명 없이 라벨만으로 HealthFC Playbook을 두 번 만들어 비교 (유료)
./run_debate_env.sh cumulate run --cap 13                 # 프로젝트별·누적 Playbook 비교 (유료, 데이터는 screen 과 같음)
./run_debate_env.sh cumulate report                       # 결과 (API 호출 없음)
./run_debate_env.sh cumulate own --cap 0.8                # 누적 Playbook에서 해당 프로젝트의 규칙만 남겨 같은 항목을 다시 라벨 (유료)
./run_debate_env.sh similar run --cap 3.5                 # 비슷한 두 프로젝트(HealthFC, PubHealth)를 이어 비교 (유료, cumulate 결과 필요)
./run_debate_env.sh lineage probe --cap 1                 # 보도자료 5건으로 답 형식과 단가 확인 (유료, ext_data/raw/fakehealth 와 고정한 항목 목록 필요)
./run_debate_env.sh lineage run --cap 1                   # lineage 비교의 사전 확인 (유료, cumulate 결과 필요, 상한은 probe와 합산)
./run_debate_env.sh lineage report                        # 결과 (API 호출 없음)
./run_debate_env.sh lineage start-probe --cap 8           # 뉴스 10건으로 답 형식과 단가 확인 (유료)
./run_debate_env.sh lineage start --cap 8                 # lineage 비교의 1단계 (유료, cumulate 결과 필요, 상한은 start-probe와 합산)
./run_debate_env.sh lineage start-report                  # 결과 (API 호출 없음)
./run_debate_env.sh lineage speed-probe --cap 6           # 배우는 보도자료 10건으로 이어받은 규칙의 수정과 단가 확인 (유료)
./run_debate_env.sh lineage speed --cap 6                 # lineage 비교의 2단계 (유료, 1단계 결과 필요, 상한은 speed-probe와 합산)
./run_debate_env.sh lineage speed-report                  # 결과 (API 호출 없음)
./run_debate_env.sh principles run --cap 1.0              # 규칙을 공통 원칙으로 바꿔 상대 프로젝트의 출발점 비교 (유료, similar 결과 필요)
./run_debate_env.sh principles report                     # 결과 (API 호출 없음)
./run_debate_env.sh inherit run --cap 5                   # 세 task의 출발점: Playbook 없음 대 다른 두 task의 Playbook (유료)
./run_debate_env.sh inherit report                        # 결과 (API 호출 없음)
./run_debate_env.sh medcalc run --cap 1.8                 # 의료 계산에서 네 조건 비교 (유료, ext_data/raw/medcalc 필요)
./run_debate_env.sh medcalc report                        # 결과 (API 호출 없음)
./run_debate_env.sh medcalc main --cap 4.5                # 의료 계산 본실험 (유료, medcalc run 과 같은 데이터)
./run_debate_env.sh medcalc main-report                   # 결과 (API 호출 없음)
./run_debate_env.sh headroom run --cap 0.5                # 다음 과제의 여지 확인 (유료, ext_data/raw/{medcalc,medec} 필요)
./run_debate_env.sh headroom report                       # 결과 (API 호출 없음)
./run_debate_env.sh beans run --cap 0.5                   # 이미지 사전 확인 (유료, ext_data/raw/beans/train 필요)
./run_debate_env.sh beans report                          # 결과 (API 호출 없음)
./run_debate_env.sh beans grow --cap 2                    # Beans 사진 성장 실험 (유료, ext_data/raw/beans/{train,validation,test} 필요)
./run_debate_env.sh beans grow-report                     # 결과 (API 호출 없음)
./run_debate_env.sh beans route --cap 1                   # Beans 사진에서 AI가 맡는 비율 (유료, beans grow 의 결과 필요)
./run_debate_env.sh beans route-report                    # 결과 (API 호출 없음)
./run_debate_env.sh speech run --cap 0.5                  # 오디오 사전 확인 (유료, ext_data/raw/speechocean 과 models.local.json 의 listeners 필요)
./run_debate_env.sh speech recheck --cap 1.5              # 쓰지 않은 녹음으로 같은 기준을 한 번 더 확인 (유료)
./run_debate_env.sh speech report                         # 결과 (API 호출 없음)
./run_debate_env.sh speech grow --cap 1.5                 # 오디오 성장 실험 (유료, recheck 통과와 beans grow 의 결과 필요)
./run_debate_env.sh speech grow-report                    # 결과 (API 호출 없음)
./run_debate_env.sh endoscapes run --cap 0.5              # 수술 프레임 사전 확인 (유료, ext_data/raw/endoscapes 에 라벨 표와 train 프레임 필요)
./run_debate_env.sh endoscapes compare --cap 0.5          # 두 장면을 나란히 보여 주고 충족한 쪽을 고르게 한다 (유료, 탈락 원인 확인용)
./run_debate_env.sh endoscapes report                     # 결과 (API 호출 없음)
.venv/bin/python -m sb.huqin                              # 후친 클립 200개를 받아 프레임을 뽑는다 (모델 호출 없음, macOS 필요)
./run_debate_env.sh huqin run --cap 0.5                   # 주법 구분 사전 확인 (유료, beans grow 의 결과 필요)
./run_debate_env.sh huqin compare --cap 0.5               # 자주 헷갈린 두 주법을 나란히 들려주고 구분하는지 본다 (유료, 결과 해석용)
./run_debate_env.sh huqin report                          # 결과 (API 호출 없음)
./run_debate_env.sh huqin grow --cap 1.5                  # 주법 성장 실험 (유료, 소리 700개를 먼저 받음, speech grow 의 결과 필요)
./run_debate_env.sh huqin grow-report                     # 결과 (API 호출 없음)
.venv/bin/python -m sb.sapsucker                          # 새소리 200개를 받는다 (약 1.1 GB, 모델 호출 없음, macOS 필요)
./run_debate_env.sh sapsucker run --cap 0.5               # 새소리 구분 사전 확인 (유료, beans grow 의 결과 필요)
./run_debate_env.sh sapsucker report                      # 결과 (API 호출 없음)
./run_debate_env.sh similar report                        # 결과 (API 호출 없음)
./run_debate_env.sh cumulate own-report                   # 모든 규칙을 넣었을 때, 프로젝트별과 비교 (API 호출 없음)
./run_debate_env.sh screen run --cap 1.6                  # 후보 데이터 세 개의 상승 폭 확인 (유료, ext_data/raw/{pubhealth,faithbench,ttcw} 필요)
./run_debate_env.sh screen report                         # 결과 (API 호출 없음)
./run_debate_env.sh prep report                           # 결과 (API 호출 없음)
```

- 유료 단계는 모두 예산 상한 안에서만 돕니다. 같은 요청은 캐시에서 읽으므로 다시 실행해도 비용이 들지 않습니다.
- test 라벨은 마지막 채점에만 씁니다. Skillbook, 과제 메모, τ는 train으로만 정합니다.

## 테스트

```
for t in tests/test_*.py; do PYTHONPATH=. .venv/bin/python -c "import importlib,sys; m=importlib.import_module('tests.'+sys.argv[1]); [getattr(m,k)() for k in dir(m) if k.startswith('test_')]" $(basename $t .py); done
```
