package com.codeoj.codeojbackendquestionservice.ai;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

/** AI 辅导配置项（初始值见设计文档 13.1 / 17.2）。 */
@Data
@Component
@ConfigurationProperties(prefix = "codeoj.ai")
public class AiProperties {
    /** AI_TUTORING_ENABLED，默认关闭 */
    private boolean tutoringEnabled = false;
    private int maxAttempts = 3;
    private int maxDispatches = 5;
    private int queuedTimeoutSeconds = 30;
    private int recoveryDeadlineSeconds = 600;
    private int runBudgetSeconds = 60;
    private int writebackGraceSeconds = 30;
    private int tokenBudget = 120000;
    private int retryBaseSeconds = 2;
    private int retryMaxSeconds = 60;
    private int userRateLimitPerHour = 10;
    private int backlogThreshold = 1000;
    private int recoveryDelayMs = 5000;
    private int relayDelayMs = 1000;
    private int outboxLeaseSeconds = 15;
    private int outboxMaxAttempts = 20;
    private int codeMaxBytes = 32 * 1024;
    private int snapshotMaxBytes = 64 * 1024;
}