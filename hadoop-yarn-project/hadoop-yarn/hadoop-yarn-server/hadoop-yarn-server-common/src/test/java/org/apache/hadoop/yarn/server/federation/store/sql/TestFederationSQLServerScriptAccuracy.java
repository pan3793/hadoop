/**
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with this
 * work for additional information regarding copyright ownership.  The ASF
 * licenses this file to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 * <p>
 * http://www.apache.org/licenses/LICENSE-2.0
 * <p>
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
 * WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
 * License for the specific language governing permissions and limitations under
 * the License.
 */

package org.apache.hadoop.yarn.server.federation.store.sql;

import org.apache.hadoop.yarn.server.federation.store.impl.SQLServerFederationStateStore;
import org.junit.jupiter.api.Test;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.HashSet;
import java.util.Set;
import java.util.List;

public class TestFederationSQLServerScriptAccuracy extends FederationSQLAccuracyTest {

  private static final Logger LOG =
      LoggerFactory.getLogger(TestFederationSQLServerScriptAccuracy.class);

  private static final String SQLSERVER_COMPATIBILITY = ";sql.syntax_mss=true";

  @Override
  protected SQLServerFederationStateStore createStateStore() {
    return new SQLServerFederationStateStore();
  }

  @Override
  protected String getSQLURL() {
    return DATABASE_URL + System.currentTimeMillis() + SQLSERVER_COMPATIBILITY;
  }

  @Test
  public void checkSqlServerScriptAccuracy() throws SQLException {
    SQLServerFederationStateStore federationStateStore = (SQLServerFederationStateStore) getStateStore();
    Connection conn = federationStateStore.getConn();

    // get a list of tables
    List<String> tables = federationStateStore.getTables();
    assertEquals(8, tables.size(), "Expected each SQL Server table definition");
    try (Statement ddl = conn.createStatement()) {
      for (String table : tables) {
        ddl.execute(table);
      }
    }
    Set<String> created = new HashSet<>();
    try (ResultSet actual = conn.getMetaData().getTables(null, "PUBLIC", "%", new String[]{"TABLE"})) {
      while (actual.next()) {
        created.add(actual.getString("TABLE_NAME"));
      }
    }
    assertEquals(Set.of("APPLICATIONSHOMESUBCLUSTER", "MEMBERSHIP", "POLICIES",
        "RESERVATIONSHOMESUBCLUSTER", "MASTERKEYS", "DELEGATIONTOKENS", "SEQUENCETABLE", "VERSIONS"), created);

    LOG.info("FederationStateStore create {} tables.", tables.size());
  }
}
