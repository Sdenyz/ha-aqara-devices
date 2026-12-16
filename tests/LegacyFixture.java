// Bridge 1.1.2 loopback fixture. No external consumer or Aqara configuration.
import darkdragon.aqara.bridge.AqaraRocketMqBridgeApplication;
import darkdragon.aqara.bridge.config.BridgeProperties;
import darkdragon.aqara.bridge.mq.RocketMqHealth;
import darkdragon.aqara.bridge.mq.RocketMqMessageParser;
import darkdragon.aqara.bridge.stream.EventBroadcaster;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.web.context.WebServerApplicationContext;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

public class LegacyFixture {
    public static void main(String[] args) throws Exception {
        try (var context = SpringApplication.run(AqaraRocketMqBridgeApplication.class,
                "--server.address=127.0.0.1", "--server.port=0", "--bridge.rocketmq-enabled=false",
                "--bridge.app-id=fixture", "--bridge.app-key=fixture", "--bridge.key-id=fixture",
                "--bridge.bridge-token=synthetic", "--bridge.bridge-public-url=http://localhost",
                "--bridge.mq-namesrv-addr=127.0.0.1:1", "--bridge.heartbeat-interval-seconds=1",
                "--logging.level.root=ERROR")) {
            var state = context.getBean(EventBroadcaster.class);
            var parser = context.getBean(RocketMqMessageParser.class);
            context.getBean(BridgeProperties.class).setRocketmqEnabled(true);
            context.getBean(RocketMqHealth.class).markStarted();
            var port = ((WebServerApplicationContext) context).getWebServer().getPort();
            System.out.println("PORT " + port);
            var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
            String line;
            while ((line = input.readLine()) != null) {
                parser.parse(line).forEach(state::publish);
                System.out.println("STORED");
            }
        }
    }
}
