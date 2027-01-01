package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Python AI 服务可用性探针：仅在创建新任务前调用，失败时由门面返回 503 AI_UNAVAILABLE。
 * 历史查询与幂等重放不依赖本探针。
 */
@Component
public class AiAvailabilityProbe {

    private final String serviceUrl;
    private final int timeoutMillis;

    public AiAvailabilityProbe(@Value("${codeoj.ai.service-url:}") String serviceUrl,
                               @Value("${codeoj.ai.service-probe-timeout-ms:1200}") int timeoutMillis) {
        this.serviceUrl = serviceUrl == null ? "" : serviceUrl.trim();
        this.timeoutMillis = timeoutMillis > 0 ? Math.min(timeoutMillis, 5000) : 1200;
    }

    public boolean isAvailable() {
        if (serviceUrl.isEmpty()) {
            // 未配置探针地址时保持原有行为，便于单元测试与仅核心 OJ 的启动场景
            return true;
        }
        HttpURLConnection connection = null;
        try {
            String base = serviceUrl.endsWith("/") ? serviceUrl.substring(0, serviceUrl.length() - 1) : serviceUrl;
            connection = (HttpURLConnection) new URL(base + "/readyz").openConnection();
            connection.setRequestMethod("GET");
            connection.setConnectTimeout(timeoutMillis);
            connection.setReadTimeout(timeoutMillis);
            connection.setUseCaches(false);
            connection.setRequestProperty("Accept", "application/json");
            int status = connection.getResponseCode();
            return status >= 200 && status < 300;
        } catch (Exception unavailable) {
            return false;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }
}
