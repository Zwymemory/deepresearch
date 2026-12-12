package com.deepresearch.workflow;

import com.deepresearch.evidence.EvidenceJson;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;
import java.util.concurrent.TimeUnit;

/** Executes server-bundled, bounded profiles only. No command, path, code or test
 * expectation is accepted from the caller. The profile exercises a fixture, not
 * the application's production cache. MCP receipts fence authorization/replay. */
@Service
public class RegisteredVerificationService {
    public static final String PROFILE="cache-key-isolation/1";
    private final Path root;
    private final String python;
    @org.springframework.beans.factory.annotation.Autowired(required=false)
    private ProjectWorkspaceService projects;
    public RegisteredVerificationService(
            @Value("${deepresearch.agent.verification.directory:target/agent-verifications}") String directory,
            @Value("${deepresearch.agent.verification.python:python3}") String python) {
        this.root=Path.of(directory).toAbsolutePath().normalize();this.python=python;
    }
    public record Result(String id,String text,String title) {
        public Result(String id,String text) {this(id,text,"注册缓存夹具真实进程回执");}
    }
    public Result execute(String request,WorkflowDelegationContext grant) {
        try {
            var value=EvidenceJson.JSON.readTree(request);
            if(value!=null && ProjectWorkspaceService.PROFILE.equals(value.path("profile").asText())) {
                if(projects==null)throw new IllegalArgumentException("PROJECT_WORKSPACES_DISABLED");
                return projects.execute(grant,request);
            }
        } catch(com.fasterxml.jackson.core.JsonProcessingException invalid) {throw new IllegalArgumentException("VERIFICATION_SPEC_INVALID");}
        return execute(request);
    }
    public Result execute(String request) {
        JsonNode spec;
        try(var parser=EvidenceJson.JSON.createParser(request)) {
            spec=EvidenceJson.JSON.readTree(parser);
            if(parser.nextToken()!=null)throw new IllegalArgumentException("VERIFICATION_SPEC_INVALID");
        } catch(Exception invalid) {throw new IllegalArgumentException("VERIFICATION_SPEC_INVALID");}
        if(spec==null || !spec.isObject() || spec.size()!=2 || !PROFILE.equals(spec.path("profile").asText())
                || !spec.path("strategy").isTextual() || !Set.of("query_only","scoped_revision").contains(spec.path("strategy").asText()))
            throw new IllegalArgumentException("VERIFICATION_SPEC_INVALID");
        String id="verify-"+UUID.randomUUID(),strategy=spec.path("strategy").asText();
        Process process=null;
        try {
            Files.createDirectories(root);Path dir=Files.createDirectory(root.resolve(id));
            try {Files.setPosixFilePermissions(dir,java.nio.file.attribute.PosixFilePermissions.fromString("rwx------"));}
            catch(UnsupportedOperationException ignored) { }
            byte[] fixture;
            try(var in=getClass().getResourceAsStream("/verification/cache_key_isolation_v1.py")) {
                if(in==null)throw new IllegalStateException("VERIFICATION_PROFILE_MISSING");fixture=in.readAllBytes();
            }
            Path source=dir.resolve("profile.py"),log=dir.resolve("process.log");Files.write(source,fixture);
            var builder=new ProcessBuilder(python,"-I",source.toString(),strategy).directory(dir.toFile())
                    .redirectInput(ProcessBuilder.Redirect.from(Path.of("/dev/null").toFile()))
                    .redirectErrorStream(true).redirectOutput(log.toFile());
            builder.environment().clear();builder.environment().put("PATH",System.getenv().getOrDefault("PATH","/usr/bin:/bin"));
            builder.environment().put("LANG","en_US.UTF-8");builder.environment().put("PYTHONIOENCODING","utf-8");
            Instant started=Instant.now();long clock=System.nanoTime();process=builder.start();
            boolean exited=process.waitFor(10,TimeUnit.SECONDS);
            if(!exited) {process.destroyForcibly();process.waitFor(2,TimeUnit.SECONDS);}
            if(Files.size(log)>32768)throw new IllegalStateException("VERIFICATION_OUTPUT_TOO_LARGE");
            String output=Files.readString(log);JsonNode summary=null;
            if(exited) {
                int begin=output.lastIndexOf("\n{");String line=begin>=0?output.substring(begin+1).trim():output.trim();
                summary=EvidenceJson.JSON.readTree(line);
                if(summary.path("tests").asInt(-1)!=8 || !strategy.equals(summary.path("strategy").asText())
                        || !summary.path("failures").isInt() || !summary.path("errors").isInt()
                        || summary.path("failures").asInt()<0 || summary.path("failures").asInt()>8
                        || summary.path("errors").asInt()<0 || summary.path("errors").asInt()>8)
                    throw new IllegalStateException("VERIFICATION_OUTPUT_INVALID");
            }
            int exit=exited?process.exitValue():-1;
            boolean passed=exited && exit==0 && summary.path("failures").asInt()==0 && summary.path("errors").asInt()==0;
            var report=EvidenceJson.object("schema_version","verification-receipt/1","artifact_id",id,"profile",PROFILE,
                    "strategy",strategy,"state",exited?"COMPLETED":"TIMED_OUT","exit_code",exit,
                    "tests",exited?8:0,"passed",passed,"failures",exited?summary.path("failures").asInt():null,
                    "errors",exited?summary.path("errors").asInt():null,"failed_tests",exited?summary.path("failedTests"):List.of(),
                    "fixture_sha256",EvidenceJson.sha(new String(fixture,StandardCharsets.UTF_8)),
                    "log_sha256",EvidenceJson.sha(output),"started_at",started.toString(),"completed_at",Instant.now().toString(),
                    "duration_ms",TimeUnit.NANOSECONDS.toMillis(System.nanoTime()-clock),
                    "scope","isolated registered cache fixture; not production cache, concurrency, TTL or real ACL verification");
            String text=EvidenceJson.canonical(report);Files.writeString(dir.resolve("receipt.json"),text);
            return new Result(id,text);
        } catch(InterruptedException interrupted) {
            if(process!=null)process.destroyForcibly();Thread.currentThread().interrupt();throw new IllegalStateException("VERIFICATION_INTERRUPTED");
        } catch(Exception failure) {
            if(process!=null && process.isAlive())process.destroyForcibly();
            throw new IllegalStateException("VERIFICATION_EXECUTION_FAILED",failure);
        }
    }
    public String read(String id) {
        if(id==null || !id.matches("verify-[0-9a-f-]{36}"))throw new IllegalArgumentException("VERIFICATION_ARTIFACT_INVALID");
        if(!Files.exists(root.resolve(id)) && projects!=null)return projects.read(id);
        try {
            Path dir=root.resolve(id);String text=Files.readString(dir.resolve("receipt.json"));
            var report=EvidenceJson.JSON.readTree(text);
            if(!id.equals(report.path("artifact_id").asText()) || !PROFILE.equals(report.path("profile").asText())
                    || !report.path("log_sha256").asText().equals(EvidenceJson.sha(Files.readString(dir.resolve("process.log"))))
                    || !report.path("fixture_sha256").asText().equals(EvidenceJson.sha(Files.readString(dir.resolve("profile.py")))))
                throw new IllegalStateException("VERIFICATION_ARTIFACT_CHANGED");
            return text;
        }catch(Exception invalid){throw new IllegalStateException("VERIFICATION_ARTIFACT_UNAVAILABLE",invalid);}
    }
}
