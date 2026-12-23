package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;

/** 独立 AI Outbox 发布器：publisher confirms + 有界重试，不阻塞创建请求。 */
@Component
@ConditionalOnProperty(name = "codeoj.ai.tutoring-enabled", havingValue = "true")
public class AiTaskOutboxRelay {
    private final AiRepository repository;
    private final AiTaskOutboxStore outboxStore;
    private final AiProperties properties;
    private final RabbitTemplate rabbit;

    public AiTaskOutboxRelay(AiRepository repository, AiTaskOutboxStore outboxStore, AiProperties properties,
                             @Qualifier("aiTaskTemplate") RabbitTemplate rabbit) {
        this.repository = repository;
        this.outboxStore = outboxStore;
        this.properties = properties;
        this.rabbit = rabbit;
    }

    @Scheduled(fixedDelayString = "${codeoj.ai.relay-delay-ms:1000}")
    public void tick() {
        LocalDateTime now = repository.now();
        for (AiRepository.OutboxRow row : repository.dueOutbox(now, 20)) {
            if (!outboxStore.claim(row.eventId, now, now.plusSeconds(properties.getOutboxLeaseSeconds()))) {
                continue;
            }
            publish(row);
        }
    }

    private void publish(AiRepository.OutboxRow row) {
        MessageProperties messageProperties = new MessageProperties();
        messageProperties.setContentType(MessageProperties.CONTENT_TYPE_JSON);
        messageProperties.setDeliveryMode(MessageDeliveryMode.PERSISTENT);
        messageProperties.setMessageId(row.eventId);
        CorrelationData correlation = new CorrelationData(row.eventId);
        correlation.getFuture().addCallback(confirm -> {
            boolean returned = correlation.getReturned() != null;
            if (confirm.isAck() && !returned) {
                outboxStore.markSent(row.eventId);
            } else {
                fail(row.eventId, returned ? "UNROUTABLE" : "BROKER_NACK");
            }
        }, error -> fail(row.eventId, "CONFIRM_RESULT_UNKNOWN"));
        try {
            Message message = new Message(row.payload.getBytes(StandardCharsets.UTF_8), messageProperties);
            rabbit.send(AiTaskMessagingConfiguration.EXCHANGE, AiTaskMessagingConfiguration.ROUTING_KEY, message, correlation);
        } catch (RuntimeException unknown) {
            fail(row.eventId, "SEND_RESULT_UNKNOWN");
        }
    }

    private void fail(String eventId, String error) {
        outboxStore.markFailure(eventId, error, repository.now(), properties.getOutboxMaxAttempts());
    }
}