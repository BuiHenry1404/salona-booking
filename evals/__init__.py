"""Bộ eval hội thoại nhiều lượt, đồng bộ lên Langfuse Datasets.

Nguồn sự thật là các file JSON trong `evals/data/` (nằm trong git). Langfuse giữ
bản sao để chạy Experiment và xem trace. Điểm chấm bằng CODE trên dữ kiện
(Mongo + câu bot), không dùng LLM giám khảo (CONTEXT.md bẫy 20). Xem
`evals/README.md`.
"""
