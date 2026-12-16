# RagBase RAG Evaluation Report

## Run Metadata

| Field | Value |
| --- | --- |
| generated_at_utc | 2026-12-16T15:33:49.382177+00:00 |
| dataset_version | v1 |
| dataset_file | eval/dataset.jsonl |
| dataset_sha256 | 693fc05d4cefe663f87350970823be1790b14ed3df2f0b08696ac87808ce3d57 |
| corpus_file | eval/corpus.jsonl |
| corpus_sha256 | abacd119303110857d48b5844d7622e9fbb52d2fc66876b8e625e4607b621ff3 |
| question_count | 24 |
| corpus_document_count | 30 |
| tenant | eval-tenant |
| git_commit | 183a93c5ec9dac5dc95e18b47be5ee4f70206dd0 |
| git_dirty | True |
| embedding_model | multilingual-e5-large |
| llm_model | openai/gpt-oss-20b |
| llm_prompt_version | b0d600d305f3 |
| judge_model | openai/gpt-oss-120b |
| judge_prompt_version | 4bae14e45b23 |
| top_k_retrieval | 10 |
| top_k_generation | 5 |
| input_price_per_million | 0.17 |
| output_price_per_million | 0.36 |
| judge_input_price_per_million | 0.33 |
| judge_output_price_per_million | 0.71 |
| run_status | complete |
| baseline_file | None |

## Aggregate Metrics

| Metric | Value |
| --- | ---: |
| retrieval.recall_at_5 | 1.0000 |
| retrieval.recall_at_10 | 1.0000 |
| retrieval.mrr_at_10 | 1.0000 |
| retrieval.ndcg_at_10 | 1.0000 |
| retrieval.context_precision_at_5 | 0.2111 |
| generation.faithfulness | 1.0000 |
| generation.answer_relevance | 1.0000 |
| generation.refusal_accuracy | 1.0000 |
| generation.answerable_answer_rate | 1.0000 |
| generation.unanswerable_refusal_rate | 1.0000 |
| latency_ms.embed_p50 | 1018.54 |
| latency_ms.embed_p95 | 1251.76 |
| latency_ms.vector_query_p50 | 207.46 |
| latency_ms.vector_query_p95 | 229.59 |
| latency_ms.generation_p50 | 6410.60 |
| latency_ms.generation_p95 | 6633.39 |
| latency_ms.end_to_end_p50 | 7486.57 |
| latency_ms.end_to_end_p95 | 8002.77 |
| latency_ms.judge_p50 | 821.78 |
| latency_ms.judge_p95 | 1180.16 |
| tokens.prompt | 17515.00 |
| tokens.completion | 3100.00 |
| tokens.total | 20615.00 |
| judge_tokens.prompt | 16930.00 |
| judge_tokens.completion | 4615.00 |
| judge_tokens.total | 21545.00 |
| cost_usd.generation | 0.004094 |
| cost_usd.judge | 0.008864 |
| cost_usd.total | 0.0130 |
| counts.total_questions | 24.0000 |
| counts.answerable | 18.0000 |
| counts.unanswerable | 6.0000 |
| counts.answered | 18.0000 |
| counts.refused | 6.0000 |
| counts.judged_answers | 18.0000 |
| counts.judge_errors | 0.0000 |

## Per-Question Results

| ID | Answerable | Tags | Recall@5 | nDCG@10 | Refused | Faithfulness | Relevance | E2E ms |
| --- | --- | --- | ---: | ---: | --- | ---: | ---: | ---: |
| q001 | yes | numeric, policy | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 2292.34 |
| q002 | yes | exact-term, policy | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 2067.17 |
| q003 | yes | numeric, multi-part | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 1470.43 |
| q004 | yes | multi-doc, numeric | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 1690.38 |
| q005 | yes | numeric, on-call | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 2155.33 |
| q006 | yes | exact-term, numeric | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 1376.63 |
| q007 | yes | numeric, pricing | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 2211.70 |
| q008 | yes | numeric, billing | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 1636.21 |
| q009 | yes | numeric, policy | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 1624.33 |
| q010 | yes | numeric, retention | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 1760.62 |
| q011 | yes | exact-term, multi-part | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 8009.84 |
| q012 | yes | numeric, exact-term | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7877.48 |
| q013 | yes | identifier, api | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7724.54 |
| q014 | yes | numeric, policy | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7944.22 |
| q015 | yes | exact-term, numeric | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7578.58 |
| q016 | yes | numeric, operations | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7420.69 |
| q017 | yes | numeric, policy | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7727.05 |
| q018 | yes | numeric, operations | 1.0000 | 1.0000 | no | 1.0000 | 1.0000 | 7559.09 |
| q019 | no | unanswerable, office | n/a | n/a | yes | n/a | n/a | 8058.15 |
| q020 | no | unanswerable, company | n/a | n/a | yes | n/a | n/a | 7640.22 |
| q021 | no | unanswerable, privacy | n/a | n/a | yes | 1.0000 | 0.0000 | 7962.68 |
| q022 | no | unanswerable, financial | n/a | n/a | yes | n/a | n/a | 7560.18 |
| q023 | no | unanswerable, events | n/a | n/a | yes | n/a | n/a | 7414.38 |
| q024 | no | unanswerable, pricing | n/a | n/a | yes | n/a | n/a | 7552.44 |