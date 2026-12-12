package com.deepresearch;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/** Verifies the complete migration chain on a disposable database. */
@Testcontainers
class FlywayMigrationIT {

    @Container
    static final PostgreSQLContainer<?> POSTGRES = new PostgreSQLContainer<>(
            DockerImageName.parse("pgvector/pgvector:pg16"))
            .withDatabaseName("deepresearch")
            .withUsername("deepresearch")
            .withPassword("deepresearch");

    @Test void upgradesExistingConversationInChronologicalOrderWithoutChangingOriginals() {
        var admin=new JdbcTemplate(new DriverManagerDataSource(POSTGRES.getJdbcUrl(),POSTGRES.getUsername(),POSTGRES.getPassword()));
        admin.execute("CREATE DATABASE history_upgrade");String url=POSTGRES.getJdbcUrl().replace("/deepresearch","/history_upgrade");
        Flyway.configure().dataSource(url,POSTGRES.getUsername(),POSTGRES.getPassword()).locations("classpath:db/migration").target("28").load().migrate();
        var db=new JdbcTemplate(new DriverManagerDataSource(url,POSTGRES.getUsername(),POSTGRES.getPassword()));
        db.update("INSERT INTO light_conversation_session(session_id,tenant_id,owner_id) VALUES ('old-session','t','u')");
        for(String id:List.of("newer","older"))db.update("INSERT INTO light_conversation_turn(turn_id,session_id,tenant_id,owner_id,idempotency_key,request_hash,message,status,result,created_at) VALUES (?,'old-session','t','u',?,? ,?,'completed','{\"answer\":\"原文保留\"}',?::timestamptz)",id,id,"0".repeat(64),id,id.equals("older")?"2026-01-01T00:00:00Z":"2026-01-03T00:00:00Z");
        var before=db.queryForList("SELECT result::text FROM light_conversation_turn ORDER BY turn_id",String.class);
        Flyway.configure().dataSource(url,POSTGRES.getUsername(),POSTGRES.getPassword()).locations("classpath:db/migration").load().migrate();
        assertThat(db.queryForList("SELECT turn_id FROM light_conversation_turn ORDER BY turn_seq",String.class)).containsExactly("older","newer");
        assertThat(db.queryForList("SELECT result::text FROM light_conversation_turn ORDER BY turn_id",String.class)).isEqualTo(before);
        db.update("INSERT INTO light_conversation_turn(turn_id,session_id,tenant_id,owner_id,idempotency_key,request_hash,message,status) VALUES ('next','old-session','t','u','next',?,'next','executing')","0".repeat(64));
        assertThat(db.queryForObject("SELECT turn_seq FROM light_conversation_turn WHERE turn_id='next'",Long.class)).isEqualTo(3L);
    }

    @Test
    void appliesCompleteMigrationChainThroughV34OnCleanDatabase() {
        Flyway flyway = Flyway.configure()
                .dataSource(POSTGRES.getJdbcUrl(), POSTGRES.getUsername(), POSTGRES.getPassword())
                .locations("classpath:db/migration")
                .load();

        flyway.migrate();

        var dataSource = new DriverManagerDataSource(
                POSTGRES.getJdbcUrl(), POSTGRES.getUsername(), POSTGRES.getPassword());
        JdbcTemplate db = new JdbcTemplate(dataSource);
        assertThat(db.queryForList("""
                SELECT version FROM flyway_schema_history
                WHERE success ORDER BY installed_rank
                """, String.class)).containsExactlyElementsOf(
                List.of("1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27", "28", "29", "30", "31", "32", "33", "34"));
        assertThat(db.queryForObject("""
                SELECT count(*) FROM pg_indexes WHERE schemaname='public'
                AND tablename='research_memory_index' AND indexname='research_memory_index_scope'
                """, Integer.class)).isOne();
        assertThat(db.queryForList("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name LIKE 'personal_memory_%'",String.class))
                .containsExactlyInAnyOrder("personal_memory_organization","personal_memory_candidate");
        assertThat(db.queryForList("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name LIKE 'research_personal_memory%'",String.class))
                .containsExactlyInAnyOrder("research_personal_memory","research_personal_memory_revision");
        assertThat(db.queryForList("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema='public' AND table_name IN (
                    'dify_workflow_run', 'dify_workflow_source', 'dify_workflow_tool_call',
                    'kb_ragflow_document', 'kb_ragflow_sync_job',
                    'research_project', 'agent_research_run', 'agent_research_task',
                    'agent_research_operation', 'agent_research_publication',
                    'agent_evidence_read_receipt', 'agent_evidence_record', 'agent_evidence_check',
                    'agent_research_source_validation', 'agent_evidence_blocked_attempt',
                    'agent_research_criterion', 'agent_research_investigation_progress',
                    'agent_research_requirements', 'agent_research_requirement_binding')
                ORDER BY table_name
                """, String.class)).containsExactly(
                "agent_evidence_blocked_attempt", "agent_evidence_check",
                "agent_evidence_read_receipt", "agent_evidence_record",
                "agent_research_criterion", "agent_research_investigation_progress",
                "agent_research_operation", "agent_research_publication",
                "agent_research_requirement_binding", "agent_research_requirements",
                "agent_research_run", "agent_research_source_validation", "agent_research_task",
                "dify_workflow_run", "dify_workflow_source", "dify_workflow_tool_call",
                "kb_ragflow_document", "kb_ragflow_sync_job", "research_project");
    }
}
