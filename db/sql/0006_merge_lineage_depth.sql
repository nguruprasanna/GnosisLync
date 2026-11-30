-- 0006: the merge-lineage walk reports when it reaches its depth limit, so deeper evidence fails closed.
-- PostgreSQL cannot change RETURNS TABLE with CREATE OR REPLACE, hence DROP and CREATE (grants re-applied by
-- the migration).

DROP FUNCTION gnosis_merged_into(uuid[]);

-- Entities merged into any of p_members, directly or through a chain of at most 32 merges, each attributed to
-- the member it ends in. ``truncated`` is true for an entity found beyond the limit: the walk stopped there,
-- so the caller must block that member. SECURITY DEFINER so the policy check sees merges regardless of the
-- caller's row-level security; it returns ids only (the caller then fails closed on ids it cannot see), and
-- nothing outside a request context.
CREATE FUNCTION gnosis_merged_into(p_members uuid[])
RETURNS TABLE (entity_id uuid, member_id uuid, truncated boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH RECURSIVE merged(entity_id, member_id, depth) AS (
    SELECT e.entity_id, e.merged_into, 1
    FROM knowledge_entity e
    WHERE e.merged_into = ANY (p_members) AND gnosis_ctx_active()
    UNION
    SELECT e.entity_id, m.member_id, m.depth + 1
    FROM knowledge_entity e JOIN merged m ON e.merged_into = m.entity_id
    WHERE m.depth <= 32
  )
  SELECT entity_id, member_id, bool_or(depth > 32) FROM merged
  WHERE entity_id <> ALL (p_members)
  GROUP BY entity_id, member_id
$$;
