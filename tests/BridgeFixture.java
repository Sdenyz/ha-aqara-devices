// Test launcher only. Runs the unmodified BRIDGE-001 classes with no external consumer.
import darkdragon.aqara.bridge.AqaraRocketMqBridgeApplication;
import darkdragon.aqara.bridge.config.BridgeProperties;
import darkdragon.aqara.bridge.journal.EventJournal;
import darkdragon.aqara.bridge.mq.RocketMqHealth;
import darkdragon.aqara.bridge.mq.RocketMqMessageParser;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.web.context.WebServerApplicationContext;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

public class BridgeFixture {
    public static void main(String[] args) throws Exception {
        try (var context = SpringApplication.run(AqaraRocketMqBridgeApplication.class,
                "--server.address=127.0.0.1", "--server.port=0", "--bridge.rocketmq-enabled=false",
                "--bridge.app-id=fixture", "--bridge.app-key=fixture", "--bridge.key-id=fixture",
                "--bridge.bridge-token=synthetic", "--bridge.bridge-public-url=http://localhost",
                "--bridge.mq-namesrv-addr=127.0.0.1:1", "--bridge.journal-directory=" + args[0],
                "--bridge.heartbeat-interval-seconds=1", "--logging.level.root=ERROR")) {
            var journal = context.getBean(EventJournal.class);
            var parser = context.getBean(RocketMqMessageParser.class);
            var broker = context.getBean(RocketMqHealth.class);
            if (!journal.isOpen()) throw new IllegalStateException("No test journal");
            // ApplicationRunner already skipped RocketMQ startup. Supply synthetic health inputs.
            context.getBean(BridgeProperties.class).setRocketmqEnabled(true);
            broker.brokerResponded();
            broker.updateReadiness(true, 1);
            var port = ((WebServerApplicationContext) context).getWebServer().getPort();
            System.out.println("PORT " + port);
            var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
            String line;
            while ((line = input.readLine()) != null) {
                if (line.equals("gap")) {
                    journal.gap("readiness_lost");
                } else {
                    var reports = parser.parseDetailed(line);
                    if (reports.ignored()) throw new IllegalArgumentException();
                    journal.append(line.getBytes(StandardCharsets.UTF_8), reports.entries(),
                            System.currentTimeMillis(), 0, false);
                }
                System.out.println("STORED");
            }
        }
    }
}
