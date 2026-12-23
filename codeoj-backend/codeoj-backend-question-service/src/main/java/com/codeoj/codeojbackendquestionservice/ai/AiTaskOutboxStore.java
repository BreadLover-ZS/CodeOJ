package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;

/** Outbox 发布状态更新（独立事务，供发布确认回调调用）。 */
@Service
public class AiTaskOutboxStore {
    private final AiRepository repository;

    public AiTaskOutboxStore(AiRepository repository) { this.repository = repository; }

    @Transactional(rollbackFor = Exception.class)
    public boolean claim(String eventId, LocalDateTime now, LocalDateTime leaseUntil) {
        return repository.claimOutbox(eventId, now, leaseUntil);
    }

    @Transactional(rollbackFor = Exception.class)
    public void markSent(String eventId) {
        repository.markOutboxSent(eventId);
    }

    @Transactional(rollbackFor = Exception.class)
    public void markFailure(String eventId, String error, LocalDateTime now, int maxAttempts) {
        Integer attempts = repository.outboxAttempts(eventId);
        if (attempts == null) { return; }
        if (attempts + 1 >= maxAttempts) {
            repository.markOutboxDead(eventId, error);
            return;
        }
        long backoff = Math.min(60, 1L << Math.min(6, attempts + 1));
        repository.markOutboxRetry(eventId, now.plusSeconds(backoff), error);
    }
}