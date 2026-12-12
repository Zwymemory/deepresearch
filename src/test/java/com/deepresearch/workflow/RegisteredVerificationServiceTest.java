package com.deepresearch.workflow;

import com.deepresearch.evidence.EvidenceJson;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import java.nio.file.*;
import static org.assertj.core.api.Assertions.*;

class RegisteredVerificationServiceTest {
    @TempDir Path dir;
    @ParameterizedTest
    @ValueSource(strings={"null","{}","garbage"})
    void trailingJsonMustBeRejectedBeforeStartingAProcess(String suffix) throws Exception {
        var service=new RegisteredVerificationService(dir.toString(),"python3");
        String valid="{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"scoped_revision\"}";
        assertThatThrownBy(()->service.execute(valid+" "+suffix))
                .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("VERIFICATION_SPEC_INVALID");
        try(var paths=Files.list(dir)){assertThat(paths.count()).isZero();}
    }
    @Test void sameRegisteredProfileActuallyFailsThenPassesAndCanBeReadWithoutRerunning() throws Exception {
        var service=new RegisteredVerificationService(dir.toString(),"python3");
        var baseline=service.execute("{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"query_only\"}");
        var revision=service.execute("{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"scoped_revision\"}");
        var a=EvidenceJson.JSON.readTree(baseline.text());var b=EvidenceJson.JSON.readTree(revision.text());
        assertThat(a.path("exit_code").asInt()).isEqualTo(1);
        assertThat(a.path("failures").asInt()).isEqualTo(5);
        assertThat(a.path("tests").asInt()).isEqualTo(8);
        assertThat(b.path("exit_code").asInt()).isZero();assertThat(b.path("passed").asBoolean()).isTrue();
        assertThat(b.path("tests").asInt()).isEqualTo(8);
        assertThat(b.path("fixture_sha256")).isEqualTo(a.path("fixture_sha256"));
        assertThat(service.read(baseline.id())).isEqualTo(baseline.text());
        assertThat(service.read(revision.id())).isEqualTo(revision.text());
        try(var paths=Files.list(dir)){assertThat(paths.count()).isEqualTo(2);}
    }
    @Test void arbitraryCodePathsArgumentsAndUnknownProfilesAreRejectedBeforeCreatingAnArtifact() throws Exception {
        var service=new RegisteredVerificationService(dir.toString(),"python3");
        for(String spec:new String[]{"{}","[]","null","{\"profile\":\"shell\",\"strategy\":\"scoped_revision\"}",
                "{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"scoped_revision\",\"command\":\"echo hacked\"}",
                "{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"../escape\"}"})
            assertThatThrownBy(()->service.execute(spec)).isInstanceOf(IllegalArgumentException.class);
        try(var paths=Files.list(dir)){assertThat(paths.count()).isZero();}
        assertThatThrownBy(()->service.read("../escape")).isInstanceOf(IllegalArgumentException.class);
    }
    @Test void changedOrMissingProcessArtifactsCannotBecomeEvidence() throws Exception {
        var service=new RegisteredVerificationService(dir.toString(),"python3");
        var receipt=service.execute("{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"scoped_revision\"}");
        Files.writeString(dir.resolve(receipt.id()).resolve("process.log"),"fabricated pass");
        assertThatThrownBy(()->service.read(receipt.id())).hasMessageContaining("VERIFICATION_ARTIFACT_UNAVAILABLE");
        assertThatThrownBy(()->service.read("verify-00000000-0000-0000-0000-000000000000"))
                .hasMessageContaining("VERIFICATION_ARTIFACT_UNAVAILABLE");
    }
}
