-- A schema of its own for LangGraph's checkpoint tables (ADR 0009). LangGraph creates and upgrades the
-- tables inside it with AsyncPostgresSaver.setup(); everything else in the database still changes only here.
create schema if not exists langgraph;
