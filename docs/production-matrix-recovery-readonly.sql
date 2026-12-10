-- 矩阵后置处理生产取证。只读；由 DBA 在已确认的目标库执行。
-- 使用支持具名绑定的客户端，不拼接字符串。
-- org_id: 目标机构；from_time/until_time: 流程结束时间 [from_time, until_time)。
-- application_id: P2 选定的精确申请；action_ref_id: 生产确认的表单动作 RefId。

-- P0：先核对生产结构，列缺失时停止相应查询并返回结构差异。
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('gxp_tms_flow_training_matrix', 'act_hi_procinst',
    'gxp_tms_training_topic', 'gxp_tms_training_matrix_position_skill',
    'gxp_tms_position_training_matrix', 'gxp_tms_periodic_training',
    'cpm_bizflows_design')
ORDER BY TABLE_NAME, ORDINAL_POSITION;

-- P1：统计结束流程中的业务异常候选，不能把所有候选直接视为需补偿。
SELECT COUNT(*) AS candidate_count,
       SUM(CASE WHEN COALESCE(f.flow_status, '') <> 'completed' THEN 1 ELSE 0 END) AS main_not_completed,
       SUM(CASE WHEN f.flow_status = 'completed' THEN 1 ELSE 0 END) AS completed_with_issue
FROM gxp_tms_flow_training_matrix f
JOIN act_hi_procinst p ON p.PROC_INST_ID_ = f.incident
WHERE f.isDeleted = 0 AND f.org_id = :org_id
  AND p.STATE_ = 'COMPLETED'
  AND p.END_TIME_ >= :from_time AND p.END_TIME_ < :until_time
  AND (COALESCE(f.flow_status, '') <> 'completed'
       OR COALESCE(f.flow_error, '') <> ''
       OR EXISTS (SELECT 1 FROM gxp_tms_training_topic t
                  WHERE t.ref_id = f.id AND t.isDeleted = 0 AND t.matrix_status = 'to_be_modified'));

-- P2：限量候选，连同流程业务键不匹配项返回，不能静默排除身份错误。
SELECT f.id AS application_id, f.org_id, f.member_id, f.incident, f.process,
       f.pos_training_matrix_id, f.flow_status, f.flow_error, f.lastModificationTime,
       p.BUSINESS_KEY_, p.PROC_DEF_ID_, p.STATE_, p.END_TIME_,
       CASE WHEN p.BUSINESS_KEY_ = f.id THEN 'matched' ELSE 'mismatch' END AS workflow_identity
FROM gxp_tms_flow_training_matrix f
JOIN act_hi_procinst p ON p.PROC_INST_ID_ = f.incident
WHERE f.isDeleted = 0 AND f.org_id = :org_id
  AND p.STATE_ = 'COMPLETED'
  AND p.END_TIME_ >= :from_time AND p.END_TIME_ < :until_time
  AND (COALESCE(f.flow_status, '') <> 'completed'
       OR COALESCE(f.flow_error, '') <> ''
       OR EXISTS (SELECT 1 FROM gxp_tms_training_topic t
                  WHERE t.ref_id = f.id AND t.isDeleted = 0 AND t.matrix_status = 'to_be_modified'))
ORDER BY p.END_TIME_, f.id
LIMIT 201;

-- P3：单笔申请、生效指针与流程实际定义；身份不匹配先解决，不能猜对象。
SELECT f.id AS application_id, f.org_id, f.member_id, f.flow_status, f.flow_error,
       f.lastModificationTime AS application_modified,
       f.pos_training_matrix_id, m.id AS matrix_id, m.member_id AS matrix_member_id,
       m.status AS matrix_status, m.effective_source_id, m.draft_id,
       m.lastModificationTime AS matrix_modified,
       p.PROC_INST_ID_, p.BUSINESS_KEY_, p.PROC_DEF_ID_, p.STATE_, p.END_TIME_
FROM gxp_tms_flow_training_matrix f
LEFT JOIN gxp_tms_position_training_matrix m
       ON m.id = f.pos_training_matrix_id AND m.org_id = f.org_id AND m.isDeleted = 0
LEFT JOIN act_hi_procinst p ON p.PROC_INST_ID_ = f.incident
WHERE f.id = :application_id AND f.org_id = :org_id AND f.isDeleted = 0;

-- P4a：申请要求和当前生效主题并读；ref_id 的角色分列，不按名称合并。
SELECT t.id, t.orgId, t.ref_id, t.matrix_status, t.source_type,
       t.file_id, t.file_ver_id, t.file_version, t.copy_from_id, t.unique_id,
       t.related_skill_id, t.related_skill_version, t.lastModificationTime
FROM gxp_tms_training_topic t
WHERE t.isDeleted = 0
  AND EXISTS (SELECT 1 FROM gxp_tms_flow_training_matrix f
              LEFT JOIN gxp_tms_position_training_matrix m
                ON m.id = f.pos_training_matrix_id AND m.org_id = f.org_id AND m.isDeleted = 0
              WHERE f.id = :application_id AND f.org_id = :org_id AND f.isDeleted = 0
                AND t.ref_id IN (f.id, m.effective_source_id))
ORDER BY t.ref_id, t.id;

-- P4b：同样读取申请技能和生效技能，防止仅修主题遗漏技能。
SELECT s.id, s.org_id, s.ref_id, s.status, s.source_type,
       s.skill_id, s.skill_version, s.file_id, s.file_ver_id, s.file_version,
       s.copy_from_id, s.unique_id, s.lastModificationTime
FROM gxp_tms_training_matrix_position_skill s
WHERE s.isDeleted = 0
  AND EXISTS (SELECT 1 FROM gxp_tms_flow_training_matrix f
              LEFT JOIN gxp_tms_position_training_matrix m
                ON m.id = f.pos_training_matrix_id AND m.org_id = f.org_id AND m.isDeleted = 0
              WHERE f.id = :application_id AND f.org_id = :org_id AND f.isDeleted = 0
                AND s.ref_id IN (f.id, m.effective_source_id))
ORDER BY s.ref_id, s.id;

-- P5：本申请留错的周期记录。空结果不证明周期维护没执行或没有部分写入。
SELECT c.id, c.org_id, c.training_task_id, c.position_id, c.status,
       c.is_void, c.void_reason, c.voided_at_date,
       c.error, c.error_text, c.error_id, c.lastModificationTime
FROM gxp_tms_periodic_training c
WHERE c.org_id = :org_id AND c.error_id = :application_id AND c.isDeleted = 0
ORDER BY c.id;

-- P6：当前草稿、当前发布和历史发布的时间/长度；用于锁定异常时实际副本。
-- 不在这里回传完整动作 JSON 或生成代码；精确节点另按版本取证。
SELECT id, ref_Id, code, is_publish, isDeleted, creationTime, lastModificationTime,
       CHAR_LENGTH(data) AS data_length, CHAR_LENGTH(csharp_code) AS csharp_length
FROM cpm_bizflows_design
WHERE ref_Id = :action_ref_id AND (isDeleted = 0 OR is_publish = 1)
ORDER BY creationTime, id;
