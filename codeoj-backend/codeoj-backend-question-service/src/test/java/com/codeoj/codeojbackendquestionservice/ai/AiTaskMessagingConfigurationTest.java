package com.codeoj.codeojbackendquestionservice.ai;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

/** P0 回归：Java 与 Python 的 AI 队列/死信路由键必须完全一致，否则 RabbitMQ 重复声明会 PRECONDITION_FAILED。 */
class AiTaskMessagingConfigurationTest {

    @Test
    void dlqRoutingKeyMatchesPythonContract() {
        assertEquals("codeoj.ai.task", AiTaskMessagingConfiguration.EXCHANGE);
        assertEquals("ai.task.dispatch", AiTaskMessagingConfiguration.ROUTING_KEY);
        assertEquals("codeoj.ai.task.dispatch", AiTaskMessagingConfiguration.QUEUE);
        assertEquals("codeoj.ai.task.dlx", AiTaskMessagingConfiguration.DLX);
        assertEquals("codeoj.ai.task.dlq", AiTaskMessagingConfiguration.DLQ);
        assertEquals("ai.task.quarantine", AiTaskMessagingConfiguration.DLQ_ROUTING_KEY);
    }
}
