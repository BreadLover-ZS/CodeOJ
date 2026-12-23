package com.codeoj.codeojbackendquestionservice.ai;

import com.codeoj.codeojbackendserviceclient.constant.InnerAuthConstant;
import com.codeoj.codeojbackendserviceclient.filter.InnerApiAuthFilter;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.util.ReflectionTestUtils;

import javax.servlet.FilterChain;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/** 9.7 内部凭据分流、白名单与 context-path 部署测试。 */
class AiInnerAuthFilterTest {

    private static final String CONTEXT = "/api/question";
    private static final String SHARED = "shared-secret-for-judge";
    private static final String AI_SECRET = "ai-only-secret";

    private InnerApiAuthFilter filter() {
        InnerApiAuthFilter filter = new InnerApiAuthFilter();
        ReflectionTestUtils.setField(filter, "innerAuthSecret", SHARED);
        ReflectionTestUtils.setField(filter, "aiInnerAuthSecret", AI_SECRET);
        return filter;
    }

    private MockHttpServletRequest request(String method, String path, String header, String secret) {
        MockHttpServletRequest request = new MockHttpServletRequest(method, CONTEXT + path);
        request.setContextPath(CONTEXT);
        if (header != null) { request.addHeader(header, secret); }
        return request;
    }

    private int run(InnerApiAuthFilter filter, MockHttpServletRequest request, FilterChain chain) throws Exception {
        MockHttpServletResponse response = new MockHttpServletResponse();
        filter.doFilter(request, response, chain);
        return response.getStatus();
    }

    @Test
    void aiWhitelistAcceptsAiSecretUnderContextPath() throws Exception {
        String[] allowed = {
                "/inner/ai-tasks/t-1/claim", "/inner/ai-tools/tutoring-context", "/inner/ai-tools/session-context",
                "/inner/ai-runs/t-1/complete", "/inner/ai-runs/t-1/fail"
        };
        for (String path : allowed) {
            FilterChain chain = mock(FilterChain.class);
            MockHttpServletRequest request = request("POST", path, InnerAuthConstant.X_AI_INNER_SECRET, AI_SECRET);
            assertEquals(200, run(filter(), request, chain), path);
            verify(chain).doFilter(eq(request), any());
        }
    }

    @Test
    void sharedSecretCannotCallAiEndpointsAndAiSecretCannotCallJudgeEndpoints() throws Exception {
        String[] judgePaths = {
                "/inner/execution/claim", "/inner/get/id", "/inner/question_submit/get/id",
                "/inner/question_submit/update", "/inner/update/stats"
        };
        for (String path : judgePaths) {
            FilterChain chain = mock(FilterChain.class);
            assertEquals(403, run(filter(), request("POST", path, InnerAuthConstant.X_AI_INNER_SECRET, AI_SECRET), chain), path);
            verifyNoInteractions(chain);
        }
        FilterChain chain = mock(FilterChain.class);
        assertEquals(403, run(filter(), request("POST", "/inner/ai-tasks/t/claim",
                InnerAuthConstant.X_INNER_SECRET, SHARED), chain));
        verifyNoInteractions(chain);
    }

    @Test
    void aiSecretIsLimitedToWhitelistAndPost() throws Exception {
        FilterChain chain = mock(FilterChain.class);
        assertEquals(403, run(filter(), request("POST", "/inner/ai-admin/tasks", InnerAuthConstant.X_AI_INNER_SECRET, AI_SECRET), chain));
        assertEquals(403, run(filter(), request("GET", "/inner/ai-tasks/t/claim", InnerAuthConstant.X_AI_INNER_SECRET, AI_SECRET), chain));
        assertEquals(403, run(filter(), request("POST", "/inner/ai-runs/t/delete", InnerAuthConstant.X_AI_INNER_SECRET, AI_SECRET), chain));
        verifyNoInteractions(chain);
    }

    @Test
    void missingAiSecretConfigurationRejectsEverything() throws Exception {
        InnerApiAuthFilter filter = new InnerApiAuthFilter();
        ReflectionTestUtils.setField(filter, "innerAuthSecret", SHARED);
        ReflectionTestUtils.setField(filter, "aiInnerAuthSecret", "");
        FilterChain chain = mock(FilterChain.class);
        assertEquals(403, run(filter, request("POST", "/inner/ai-tasks/t/claim",
                InnerAuthConstant.X_AI_INNER_SECRET, "anything"), chain));
        verifyNoInteractions(chain);
    }

    @Test
    void existingInnerApiStillRequiresSharedSecretUnderContextPath() throws Exception {
        FilterChain chain = mock(FilterChain.class);
        MockHttpServletRequest ok = request("POST", "/inner/execution/claim", InnerAuthConstant.X_INNER_SECRET, SHARED);
        assertEquals(200, run(filter(), ok, chain));
        verify(chain).doFilter(eq(ok), any());

        FilterChain blocked = mock(FilterChain.class);
        assertEquals(403, run(filter(), request("POST", "/inner/execution/claim", null, null), blocked));
        verifyNoInteractions(blocked);
    }

    @Test
    void forbiddenBodyUsesFrozenEnvelope() throws Exception {
        InnerApiAuthFilter filter = filter();
        MockHttpServletRequest request = new MockHttpServletRequest("POST", CONTEXT + "/inner/ai-tasks/t/claim");
        request.setContextPath(CONTEXT);
        MockHttpServletResponse response = new MockHttpServletResponse();
        filter.doFilter(request, response, mock(FilterChain.class));
        assertEquals(403, response.getStatus());
        assertTrue(response.getContentAsString().contains("\"errorCode\":\"AI_INNER_FORBIDDEN\""));
    }
}