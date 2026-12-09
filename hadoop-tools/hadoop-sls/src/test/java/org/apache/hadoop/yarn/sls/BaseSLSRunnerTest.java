/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
package org.apache.hadoop.yarn.sls;

import net.jcip.annotations.NotThreadSafe;
import org.apache.commons.lang3.ArrayUtils;
import org.apache.hadoop.conf.Configuration;
import org.apache.hadoop.yarn.conf.YarnConfiguration;
import org.apache.hadoop.yarn.server.resourcemanager.monitor.invariants.MetricsInvariantChecker;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Assertions;
import org.junit.jupiter.api.BeforeEach;

import java.io.File;
import org.apache.hadoop.yarn.server.resourcemanager.reservation.CapacitySchedulerPlanFollower;
import org.apache.hadoop.yarn.server.resourcemanager.reservation.FairSchedulerPlanFollower;
import org.apache.hadoop.yarn.server.resourcemanager.scheduler.capacity.CapacityScheduler;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.UUID;

import javax.script.ScriptEngineManager;

import java.util.concurrent.atomic.AtomicReference;

import org.apache.hadoop.yarn.server.resourcemanager.RMContext;
import org.apache.hadoop.yarn.server.resourcemanager.monitor.SchedulingEditPolicy;
import org.apache.hadoop.yarn.server.resourcemanager.monitor.invariants.InvariantsChecker;
import org.apache.hadoop.yarn.server.resourcemanager.monitor.invariants.ReservationInvariantsChecker;
import org.apache.hadoop.yarn.server.resourcemanager.scheduler.ResourceScheduler;

/**
 * This is a base class to ease the implementation of SLS-based tests.
 */
@NotThreadSafe
@SuppressWarnings("VisibilityModifier")
public abstract class BaseSLSRunnerTest {

  public String schedulerType;

  public String traceType;

  public String traceLocation;

  public String nodeFile;

  protected SLSRunner sls;
  protected String ongoingInvariantFile;
  protected String exitInvariantFile;

  private static final String CHECKER = "sls.test.invariant.checker";
  private static volatile MonitorResult currentResult;
  private MonitorResult result;

  private static final class MonitorResult {
    private final AtomicReference<Throwable> failure = new AtomicReference<>();
    private volatile boolean completed;
    private volatile boolean monitorInvoked;
    private volatile boolean observedReservations;
    private volatile ReservationInvariantsChecker reservationChecker;

    void checkReconciledPlan(String queue, int activeReservations) {
      try {
        reservationChecker.checkQueueCount(queue, activeReservations);
        if (activeReservations > 0) {
          observedReservations = true;
        }
        completed = true;
      } catch (RuntimeException | Error e) {
        failure.compareAndSet(null, e);
        throw e;
      }
    }
  }

  public static class CheckingCapacityPlanFollower extends CapacitySchedulerPlanFollower {
    private final MonitorResult result = currentResult;

    @Override
    protected void onPlanSynchronized(String queue, int activeReservations) {
      result.checkReconciledPlan(queue, activeReservations);
    }
  }

  public static class CheckingFairPlanFollower extends FairSchedulerPlanFollower {
    private final MonitorResult result = currentResult;

    @Override
    protected void onPlanSynchronized(String queue, int activeReservations) {
      result.checkReconciledPlan(queue, activeReservations);
    }
  }

  /** SchedulingMonitor catches policy errors; record them for the JUnit thread. */
  public static class RecordingInvariantPolicy implements SchedulingEditPolicy {
    private final MonitorResult result = currentResult;
    private InvariantsChecker checker;

    @Override
    public void init(Configuration conf, RMContext context, ResourceScheduler scheduler) {
      if (MetricsInvariantChecker.class.getName().equals(conf.get(CHECKER))) {
        checker = new MetricsInvariantChecker();
      } else {
        checker = new ReservationInvariantsChecker();
      }
      checker.init(conf, context, scheduler);
      if (checker instanceof ReservationInvariantsChecker) {
        result.reservationChecker = (ReservationInvariantsChecker) checker;
      }
    }

    @Override
    public void editSchedule() {
      try {
        result.monitorInvoked = true;
        if (checker instanceof ReservationInvariantsChecker) {
          return;
        }
        checker.editSchedule();
        result.completed = true;
      } catch (RuntimeException | Error e) {
        result.failure.compareAndSet(null, e);
        throw e;
      }
    }

    @Override
    public long getMonitoringInterval() {
      return checker.getMonitoringInterval();
    }

    @Override
    public String getPolicyName() {
      return getClass().getSimpleName();
    }
  }

  private void assertMonitorHealthy() {
    if (result != null && result.failure.get() != null) {
      throw new AssertionError("Scheduled invariant failed", result.failure.get());
    }
  }

  protected SLSRunner createRunner(Configuration conf) throws Exception {
    return new SLSRunner(conf);
  }

  @BeforeEach
  public abstract void setup();

  @AfterEach
  public void tearDown() throws InterruptedException {
    if (sls != null) {
      sls.stop();
      assertMonitorHealthy();
    }
  }

  public void runSLS(Configuration conf, long timeout) throws Exception {
    if (ongoingInvariantFile != null || exitInvariantFile != null) {
      Assertions.assertNotNull(new ScriptEngineManager().getEngineByName("JavaScript"),
          "Scripted SLS invariants require a JavaScript engine");
    }
    File tempDir = new File("target", UUID.randomUUID().toString());
    final List<Throwable> exceptionList =
        Collections.synchronizedList(new ArrayList<Throwable>());

    Thread.setDefaultUncaughtExceptionHandler(
        new Thread.UncaughtExceptionHandler() {
          @Override
          public void uncaughtException(Thread t, Throwable e) {
            e.printStackTrace();
            exceptionList.add(e);
          }
        });

    // start the simulator
    File slsOutputDir = new File(tempDir.getAbsolutePath() + "/slsoutput/");

    String[] args;

    switch (traceType) {
    case "OLD_SLS":
      args = new String[] {"-inputsls", traceLocation, "-output",
          slsOutputDir.getAbsolutePath() };
      break;
    case "OLD_RUMEN":
      args = new String[] {"-inputrumen", traceLocation, "-output",
          slsOutputDir.getAbsolutePath() };
      break;
    default:
      args = new String[] {"-tracetype", traceType, "-tracelocation",
          traceLocation, "-output", slsOutputDir.getAbsolutePath() };
    }

    if (nodeFile != null) {
      args = ArrayUtils.addAll(args, "-nodes", nodeFile);
    }

    // enable continuous invariant checks
    conf.set(YarnConfiguration.RM_SCHEDULER, schedulerType);
    if (ongoingInvariantFile != null) {
      conf.set(YarnConfiguration.RM_SCHEDULER_MONITOR_POLICIES,
          MetricsInvariantChecker.class.getCanonicalName());
      conf.setBoolean(YarnConfiguration.RM_SCHEDULER_ENABLE_MONITORS, true);
      conf.set(MetricsInvariantChecker.INVARIANTS_FILE, ongoingInvariantFile);
      conf.setBoolean(MetricsInvariantChecker.THROW_ON_VIOLATION, true);
    }

    String checker = conf.get(YarnConfiguration.RM_SCHEDULER_MONITOR_POLICIES);
    if (MetricsInvariantChecker.class.getName().equals(checker)
        || ReservationInvariantsChecker.class.getName().equals(checker)) {
      result = new MonitorResult();
      currentResult = result;
      conf.set(CHECKER, checker);
      if (checker.equals(ReservationInvariantsChecker.class.getName())) {
        conf.set(YarnConfiguration.RM_RESERVATION_SYSTEM_PLAN_FOLLOWER,
            CapacityScheduler.class.getName().equals(schedulerType)
                ? CheckingCapacityPlanFollower.class.getName() : CheckingFairPlanFollower.class.getName());
      }
      conf.set(YarnConfiguration.RM_SCHEDULER_MONITOR_POLICIES, RecordingInvariantPolicy.class.getName());
    }
    sls = createRunner(conf);
    sls.run(args);

    // wait for timeout seconds before stop, unless there is an uncaught
    // exception in which
    // case fail fast.
    while (timeout >= 0) {
      Thread.sleep(1000);

      assertMonitorHealthy();
      if (!exceptionList.isEmpty()) {
        sls.stop();
        Assertions.fail("TestSLSRunner caught exception from child thread "
            + "(TaskRunner.TaskDefinition): " + exceptionList);
        break;
      }
      timeout--;
    }
    if (result != null) {
      if (result.reservationChecker != null) {
        Assertions.assertTrue(result.observedReservations,
            "No accepted reservation was checked against a scheduler queue");
      }
      Assertions.assertTrue(result.monitorInvoked, "Configured invariant monitor never ran: " + checker);
      Assertions.assertTrue(result.completed, "Configured invariant checker never completed: " + checker);
    }
    shutdownHookInvariantCheck();
  }

  /**
   * Checks exit invariants (e.g., number of apps submitted, completed, etc.).
   */
  private void shutdownHookInvariantCheck() {

    if(exitInvariantFile!=null) {
      MetricsInvariantChecker ic = new MetricsInvariantChecker();
      Configuration conf = new Configuration();
      conf.set(MetricsInvariantChecker.INVARIANTS_FILE, exitInvariantFile);
      conf.setBoolean(MetricsInvariantChecker.THROW_ON_VIOLATION, true);
      ic.init(conf, null, null);
      ic.editSchedule();
    }
  }

}
