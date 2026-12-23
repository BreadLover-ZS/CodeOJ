package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.LocalDateTime;

/** 恢复扫描器：RUNNING 过期 / QUEUED 超时 / RETRY_WAIT 到期（8.2/8.3）。 */
@Component
@ConditionalOnProperty(name = "codeoj.ai.tutoring-enabled", havingValue = "true")
public class AiTaskRecovery {
    private final AiRepository repository;
    private final AiTaskCommands commands;
    private final AiProperties properties;

    public AiTaskRecovery(AiRepository repository, AiTaskCommands commands, AiProperties properties) {
        this.repository = repository;
        this.commands = commands;
        this.properties = properties;
    }

    @Scheduled(fixedDelayString = "${codeoj.ai.recovery-delay-ms:5000}")
    public void tick() {
        LocalDateTime now = repository.now();
        LocalDateTime queuedBefore = now.minusSeconds(properties.getQueuedTimeoutSeconds());
        for (String taskId : repository.recoverableTaskIds(now, queuedBefore)) {
            commands.recover(taskId);
        }
    }
}