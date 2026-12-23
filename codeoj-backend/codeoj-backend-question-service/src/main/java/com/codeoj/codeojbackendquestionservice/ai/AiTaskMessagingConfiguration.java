package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.amqp.core.*;
import org.springframework.amqp.rabbit.connection.ConnectionFactory;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** AI 任务独立 MQ 拓扑（9.4）：exchange codeoj.ai.task / queue codeoj.ai.task.dispatch / DLQ。 */
@Configuration
@ConditionalOnProperty(name = "codeoj.ai.tutoring-enabled", havingValue = "true")
public class AiTaskMessagingConfiguration {
    public static final String EXCHANGE = "codeoj.ai.task";
    public static final String ROUTING_KEY = "ai.task.dispatch";
    public static final String QUEUE = "codeoj.ai.task.dispatch";
    public static final String DLX = "codeoj.ai.task.dlx";
    public static final String DLQ = "codeoj.ai.task.dlq";
    public static final String DLQ_ROUTING_KEY = "ai.task.quarantine"; // 与 Python mq_dlq_routing_key 保持一致

    @Bean
    public Declarables aiTaskTopology() {
        DirectExchange exchange = new DirectExchange(EXCHANGE, true, false);
        DirectExchange dead = new DirectExchange(DLX, true, false);
        Queue queue = QueueBuilder.durable(QUEUE).deadLetterExchange(DLX).deadLetterRoutingKey(DLQ_ROUTING_KEY).build();
        Queue dlq = QueueBuilder.durable(DLQ).build();
        return new Declarables(exchange, dead, queue, dlq,
                BindingBuilder.bind(queue).to(exchange).with(ROUTING_KEY),
                BindingBuilder.bind(dlq).to(dead).with(DLQ_ROUTING_KEY));
    }

    @Bean("aiTaskTemplate")
    public RabbitTemplate aiTaskTemplate(ConnectionFactory connectionFactory) {
        RabbitTemplate template = new RabbitTemplate(connectionFactory);
        template.setMandatory(true);
        template.setReturnsCallback(returned -> { }); // 路由结果从 CorrelationData 读取，不记录消息体
        return template;
    }
}