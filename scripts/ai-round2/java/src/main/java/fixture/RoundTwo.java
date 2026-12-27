package fixture;

import com.codeoj.codeojbackendmodel.model.entity.User;
import com.codeoj.codeojbackendserviceclient.service.UserFeignClient;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.web.bind.annotation.*;
import java.util.*;

@SpringBootApplication(scanBasePackages={"fixture","com.codeoj.codeojbackendquestionservice.ai",
        "com.codeoj.codeojbackendserviceclient.filter"})
@EnableScheduling
public class RoundTwo {
    public static void main(String[] args) { SpringApplication.run(RoundTwo.class, args); }

    @Bean
    UserFeignClient accounts() {
        return request -> new User("other".equals(request.getHeader("X-Test-Actor")) ? 11L : 10L);
    }
}

/** Test-only readback on the private compose network. */
@RestController
class Evidence {
    private final JdbcTemplate jdbc;
    Evidence(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    @GetMapping("/fixture/events/{id}")
    List<Map<String,Object>> events(@PathVariable("id") String id) {
        return jdbc.queryForList("SELECT payload,publishState FROM ai_task_outbox WHERE taskId=? ORDER BY dispatchGeneration", id);
    }

    @GetMapping("/fixture/submission")
    Map<String,Object> submission() {
        return jdbc.queryForMap("SELECT status,judgeInfo,code FROM question_submit WHERE id=5001");
    }
}
