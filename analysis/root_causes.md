# Root-cause ledger (written by hand after reading a trace)

`analysis/classify.py` gives the symptom from the logs. The root cause needs a person: open the trial's
`agent/*.txt`, `verifier/` and deliverables, then add one row. Only what the trace shows; no guesses.

Classes: context (the right information never reached the model), retrieval (it existed, was not found),
contradiction (conflicting sources resolved wrongly), reasoning, planning, model capability, execution (tool,
format or file error), verification (a check missed it or passed it), ambiguity (the task can be read two ways).

| date | run | task | score | symptom | root cause | evidence (file, line) | config / model | corrective action | verified by |
|---|---|---|--:|---|---|---|---|---|---|
| 2026-11-21 | gemma-full-1120-2149 | data-center-site-model | 0.000 | gate_zero | execution | grader metrics: 7 gate errors "no tessellatable Body: Representation is NULL" | legacy / gemma-4-31b | `checks` now flags IFC products without Representation | to be measured |
| 2026-11-21 | gemma-full-1120-2149 | 15 tasks | 0.000 | provider | (not a harness result) | 429 daily_token_limit_exceeded, concurrency 2/4 | legacy / gemma-4-31b | TOKEN_BUDGET, trials <= 2 | P0 runs |
| 2026-11-24 | p0 (4 koşu) | 10 görev koşusu | 0.000 | no_output | execution (bütçe keşifte bitti, dosya yazılmadı) | classify: budget 93-103%*, glm 14-17 sıkıştırma, exec_status ERR_NO_SUBMISSION | K0/legacy, gemma ve glm | `guard` kontrol noktaları (01940a5) | simülasyonda doğrulandı; gerçek ölçüm yok |
| 2026-11-24 | p0-gemma | data-hall-mep-routing | 0.000 | gate_zero | execution | grader exec_status=ERR_EXEC (solution.py çalışmıyor) | K0 ve legacy | `checks` içe aktarma denetimi (2e9225c) | birim testi; gerçek ölçüm yok |

## g6 inceleme (2026-11-29, gemma-4-31b, harness 1adad03; g5 K2 ile karşılaştırmalı)
- write_file kaybı: worker'ın 83 write_file çağrısının 27'si dosyaya ulaşmadı (g5 K2 10/21, g6 K2 7/32, K2r 10/30). Hata metni kayıtlarda yok (argümanlar 400 karakterde kesiliyor); olası neden eksik `path` (doğrulanmadı).
- Yalnız başlık satırlı teslim: K2r frame `construction_sequence.csv` ve `occupancy_report.csv`; guard yalnız boyuta baktığı için missing=0 dedi; frame 0.151 -> 0 (n=1).
- Betik döngüsü: data-hall üç koşuda python çalıştırmalarının 25/26'sı hata verdi (ifcopenshell API yanlış kullanımı). lv (iki g6 koşusu) bütçe bitene kadar çalışan çıktı üretemedi (SyntaxError, UnboundLocalError vb.), teslim yok.
- reqs: requirements.csv altı K2r görevinin hiçbirinde model tarafından açılmadı; yalnız prompt'taki özet gitti.
