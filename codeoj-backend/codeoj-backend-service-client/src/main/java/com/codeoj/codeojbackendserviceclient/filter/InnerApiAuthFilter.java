package com.codeoj.codeojbackendserviceclient.filter;

import com.codeoj.codeojbackendserviceclient.constant.InnerAuthConstant;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.util.StringUtils;
import org.springframework.web.filter.OncePerRequestFilter;

import javax.servlet.FilterChain;
import javax.servlet.ServletException;
import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;

/**
 * 内部接口鉴权过滤器。
 *
 * <p>按“剥离 context-path 后的路径”分流：
 * <ul>
 *   <li>/inner/ai-*：仅接受 {@link InnerAuthConstant#X_AI_INNER_SECRET}，且只允许冻结契约中的五个 AI 接口；</li>
 *   <li>其余 /inner/**：维持共享密钥 {@link InnerAuthConstant#X_INNER_SECRET} 校验。</li>
 * </ul>
 * 两套凭据互不通用，失败仅记录来源 IP 与路径，不记录密钥值。
 */
@Slf4j
@Component
public class InnerApiAuthFilter extends OncePerRequestFilter {

    private static final String AI_INNER_PREFIX = "/inner/ai-";
    private static final String INNER_PREFIX = "/inner/";
    private static final List<Pattern> AI_WHITELIST = Arrays.asList(
            Pattern.compile("^/inner/ai-tasks/[^/]+/claim$"),
            Pattern.compile("^/inner/ai-tools/tutoring-context$"),
            Pattern.compile("^/inner/ai-tools/session-context$"),
            Pattern.compile("^/inner/ai-runs/[^/]+/complete$"),
            Pattern.compile("^/inner/ai-runs/[^/]+/fail$")
    );

    @Value("${codeoj.inner-auth-secret:codeoj-default-inner-secret}")
    private String innerAuthSecret;

    @Value("${codeoj.ai-inner-auth-secret:}")
    private String aiInnerAuthSecret;

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain filterChain)
            throws ServletException, IOException {
        String path = innerPath(request);
        if (path.startsWith(AI_INNER_PREFIX)) {
            if (!aiAuthorized(request, path)) {
                log.warn("AI 内部接口鉴权失败，来源: {}，路径: {}", request.getRemoteAddr(), path);
                forbidden(response);
                return;
            }
        } else if (path.startsWith(INNER_PREFIX)) {
            String secret = request.getHeader(InnerAuthConstant.X_INNER_SECRET);
            if (!StringUtils.hasText(secret) || !constantTimeEquals(innerAuthSecret, secret)) {
                log.warn("内部接口鉴权失败，来源: {}，路径: {}", request.getRemoteAddr(), path);
                forbidden(response);
                return;
            }
        }
        filterChain.doFilter(request, response);
    }

    /** 剥离 context-path，仅保留 /inner/... 部分用于分流。 */
    static String innerPath(HttpServletRequest request) {
        String uri = request.getRequestURI();
        String path = uri == null ? "" : uri;
        String context = request.getContextPath();
        if (context != null && !context.isEmpty() && path.startsWith(context)) {
            path = path.substring(context.length());
        }
        int index = path.indexOf("/inner/");
        if (index > 0) {
            path = path.substring(index);
        }
        return path.isEmpty() ? "/" : path;
    }

    private boolean aiAuthorized(HttpServletRequest request, String path) {
        if (!StringUtils.hasText(aiInnerAuthSecret)) {
            return false;
        }
        String secret = request.getHeader(InnerAuthConstant.X_AI_INNER_SECRET);
        if (!StringUtils.hasText(secret) || !constantTimeEquals(aiInnerAuthSecret, secret)) {
            return false;
        }
        if (!"POST".equalsIgnoreCase(request.getMethod())) {
            return false;
        }
        for (Pattern allowed : AI_WHITELIST) {
            if (allowed.matcher(path).matches()) {
                return true;
            }
        }
        return false;
    }

    private static boolean constantTimeEquals(String expected, String actual) {
        if (expected == null || actual == null) {
            return false;
        }
        return MessageDigest.isEqual(expected.getBytes(StandardCharsets.UTF_8), actual.getBytes(StandardCharsets.UTF_8));
    }

    private static void forbidden(HttpServletResponse response) throws IOException {
        response.setStatus(HttpServletResponse.SC_FORBIDDEN);
        response.setCharacterEncoding(StandardCharsets.UTF_8.name());
        response.setContentType("application/json;charset=UTF-8");
        response.getWriter().write("{\"errorCode\":\"AI_INNER_FORBIDDEN\",\"message\":\"无权限\"}");
    }
}