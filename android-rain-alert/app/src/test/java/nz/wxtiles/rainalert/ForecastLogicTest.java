package nz.wxtiles.rainalert;

import org.junit.Test;
import java.time.Instant;
import java.util.Arrays;
import java.util.List;
import static org.junit.Assert.*;

public class ForecastLogicTest {
    @Test public void coverageKeepsMissingSeparateFromDryAndRain() {
        ForecastLogic.Coverage coverage = new ForecastLogic.Coverage();
        coverage.add(128);
        assertFalse(coverage.rain);
        assertFalse(coverage.unknown);
        coverage.add(0);
        assertTrue(coverage.unknown);
        coverage.add(255);
        assertTrue(coverage.rain);
        assertThrows(IllegalArgumentException.class, () -> coverage.add(42));
    }

    @Test public void windowCoversNowToFortyMinutesIncludingBracketingFrames() {
        Instant t = Instant.parse("2026-01-01T00:00:00Z");
        List<Instant> times = Arrays.asList(t, t.plusSeconds(600), t.plusSeconds(1200),
                t.plusSeconds(1800), t.plusSeconds(2400), t.plusSeconds(3000), t.plusSeconds(3600));
        assertEquals(Arrays.asList(1, 2, 3, 4, 5, 6), ForecastLogic.window(times, t.plusSeconds(900)));
    }

    @Test public void missingAndExpiredFramesAreRejected() {
        Instant t = Instant.parse("2026-01-01T00:00:00Z");
        assertThrows(IllegalArgumentException.class,
                () -> ForecastLogic.window(Arrays.asList(t, t.plusSeconds(1200)), t));
        assertThrows(IllegalArgumentException.class,
                () -> ForecastLogic.window(Arrays.asList(t, t.plusSeconds(600)), t));
        assertThrows(IllegalArgumentException.class,
                () -> ForecastLogic.validateFreshness(t, t.plusSeconds(1201)));
        assertThrows(IllegalArgumentException.class,
                () -> ForecastLogic.validateFreshness(t, t.minusSeconds(121)));
    }

    @Test public void pixelUsesMercatorAndWrapsNewZealandLongitudes() {
        int[] p = ForecastLogic.pixel(-40, -175, -48, 170, -33, 190, 300, 300);
        assertEquals(225, p[0]);
        assertTrue(p[1] > 130 && p[1] < 150);
        assertThrows(IllegalArgumentException.class,
                () -> ForecastLogic.pixel(-50, 175, -48, 165, -33, 180, 300, 300));
    }
}
