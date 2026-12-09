-- Memory runs on a local embedding model (qwen3-embedding:0.6b in Ollama, 1024 dims) instead of the
-- 1536-dim paid API the first schema planned for. The table is still empty, so nothing is lost.
-- `model` stays on every row: memory_lookup compares only vectors from the same model.
drop index if exists fact_embeddings_embedding_idx;
delete from fact_embeddings;
alter table fact_embeddings alter column embedding type vector(1024);
create index fact_embeddings_embedding_idx on fact_embeddings using hnsw (embedding vector_cosine_ops);
