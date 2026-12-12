package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.*;
import org.springframework.web.server.ResponseStatusException;

class PersonalMemoryTest {
    @Test void validatesUnicodeBoundsAndNormalizesIdentityWithoutFlatteningContent() {
        assertThat(PersonalMemoryService.key(" ＪＡＶＡ 风格 ")).isEqualTo("java 风格");
        assertThat(PersonalMemoryService.text("😀".repeat(1600),1600)).hasSize(3200);
        assertThat(PersonalMemoryService.text(" 示例\n代码\t保留 ",1600)).isEqualTo("示例\n代码\t保留");
        assertThatThrownBy(()->PersonalMemoryService.text("😀".repeat(1601),1600)).isInstanceOf(ResponseStatusException.class);
        assertThatThrownBy(()->PersonalMemoryService.text(" ",1600)).isInstanceOf(ResponseStatusException.class);
        assertThatThrownBy(()->PersonalMemoryService.text("bad\u0000value",1600)).isInstanceOf(ResponseStatusException.class);
    }
}
