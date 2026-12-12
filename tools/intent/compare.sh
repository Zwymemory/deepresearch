#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
mvn -q compile dependency:build-classpath -Dmdep.outputFile=target/intent.cp
classpath="target/classes:$(cat target/intent.cp)"
mkdir -p target/intent-tools
javac -encoding UTF-8 -proc:none -cp "$classpath" -d target/intent-tools tools/intent/{IntentProbe,IntentComparison}.java
java -Djdk.httpclient.disableRetryConnect=true -cp "target/intent-tools:$classpath" com.deepresearch.workflow.IntentComparison "$@"
