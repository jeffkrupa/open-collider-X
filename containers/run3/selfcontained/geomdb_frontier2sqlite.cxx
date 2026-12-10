// Replicate the ATLAS geometry database (schema ATLASDD) from Frontier into one SQLite file, table by table, with CORAL.
//
// Why not the release's `geomdb2sqlite`: it was written for an Oracle source. Over Frontier it dies with std::bad_alloc
// on the first non-NULL DATE value (HVS_TAG2NODE.DATE_CREATED / DATE_LOCKED), and since it works in one transaction it
// leaves an empty file. The release's Oracle replica (oracle://atlas_dd/atlasdd) answered ORA-28000 "account is locked"
// on 2026-12-10. This program makes the same CORAL calls, with these differences:
//  - DATE columns are read as TO_CHAR(col,'YYYY-MM-DD') and written back as coral::Date (the stored value is the same
//    as in geomdb2sqlite's files);
//  - every table is its own transaction, so a rerun skips tables that are complete (same number of rows as the source);
//  - a target column gets the C++ type that a QUERY on the source returns for it, which is what Athena receives over
//    Frontier today. For a few columns the Frontier table description names another type (e.g. FSIGLIMAPPINGBRL_DATA.
//    FSIQUILLLOCATIONBRL_DATA_ID: description double, query long long; the 2017 file made from Oracle has long long too);
//    each such column is reported. Empty tables take the description's types.
// Target tables get the UNIQUE constraints geomdb2sqlite's files have (<TABLE>_ID of every *_DATA table; HVS_NODE:
// NODE_ID, NODE_NAME; HVS_TAG2NODE: TAG_NAME, TAG_ID). Values are copied with their C++ type, strings byte for byte.
//
//   geomdb_frontier2sqlite <target sqlite file> [--verify-only | --verify-deep] [--source <coral connection>] [--tables A,B,...]
//     (no option)    copy every table that is not complete in the target
//     --verify-only  only compare the number of rows of every table (source against target)
//     --verify-deep  closure test: run the query Athena's RDBRecordset makes (all columns, table-qualified names) on
//                    the source and on the target and require the same column types and the same set of rows, value
//                    for value (floating point compared bit by bit)
// Prints one line per table and a SUMMARY line. Exit code 0 only if every table passed.
// Built by conditions.sh in the Athena environment (g++ and CORAL from the release).
#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <iostream>
#include <memory>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <typeinfo>
#include <vector>

#include "CoralBase/Attribute.h"
#include "CoralBase/AttributeList.h"
#include "CoralBase/AttributeSpecification.h"
#include "CoralBase/Blob.h"
#include "CoralBase/Date.h"
#include "CoralBase/Exception.h"
#include "RelationalAccess/ConnectionService.h"
#include "RelationalAccess/IBulkOperation.h"
#include "RelationalAccess/IColumn.h"
#include "RelationalAccess/ICursor.h"
#include "RelationalAccess/IQuery.h"
#include "RelationalAccess/ISchema.h"
#include "RelationalAccess/ISessionProxy.h"
#include "RelationalAccess/ITable.h"
#include "RelationalAccess/ITableDataEditor.h"
#include "RelationalAccess/ITableDescription.h"
#include "RelationalAccess/ITransaction.h"
#include "RelationalAccess/TableDescription.h"

namespace {

typedef std::vector<std::pair<std::string, std::string>> Columns;   // name, CORAL type name

long long countRows(coral::ISchema& schema, const std::string& table) {
  std::unique_ptr<coral::IQuery> q(schema.tableHandle(table).newQuery());
  q->addToOutputList("COUNT(*)", "N");
  q->defineOutputType("N", "long long");
  coral::ICursor& cur = q->execute();
  if (!cur.next()) throw std::runtime_error("COUNT(*) gave no row for " + table);
  return cur.currentRow()[0].data<long long>();
}

Columns describe(coral::ITable& t) {
  const coral::ITableDescription& d = t.description();
  Columns cols;
  for (int i = 0; i < d.numberOfColumns(); ++i) cols.emplace_back(d.columnDescription(i).name(), d.columnDescription(i).type());
  return cols;
}

struct Result { long long source = -1, target = -1; std::string what; bool ok = false; };

// ---------------------------------------------------------------- copy
Result copyTable(coral::ISchema& ssch, coral::ISessionProxy& tgt, const std::string& name, bool verifyOnly) {
  Result r;
  coral::ITable& st = ssch.tableHandle(name);
  Columns cols = describe(st);
  r.source = countRows(ssch, name);

  tgt.transaction().start(verifyOnly);
  coral::ISchema& tsch = tgt.nominalSchema();
  if (tsch.existsTable(name)) {
    r.target = countRows(tsch, name);
    if (r.target == r.source) { tgt.transaction().commit(); r.what = "kept"; r.ok = true; return r; }
    if (!verifyOnly) tsch.dropTable(name);
  }
  if (verifyOnly) { tgt.transaction().commit(); r.what = "MISSING OR INCOMPLETE"; return r; }

  std::unique_ptr<coral::IQuery> q(st.newQuery());
  for (const auto& c : cols) {
    if (c.second == "date") { q->addToOutputList("TO_CHAR(" + c.first + ",'YYYY-MM-DD')", c.first); q->defineOutputType(c.first, "string"); }
    else q->addToOutputList(c.first);
  }
  q->setRowCacheSize(20000);
  coral::ICursor& cur = q->execute();
  bool have = cur.next();
  std::string retyped;
  if (have) {   // the type a query returns is the type Athena gets; it wins over the description
    const coral::AttributeList& row = cur.currentRow();
    for (size_t i = 0; i < cols.size(); ++i) {
      if (cols[i].second == "date") continue;
      const std::string qt = row[i].specification().typeName();
      if (qt != cols[i].second) { retyped += " " + cols[i].first + ":" + cols[i].second + "->" + qt; cols[i].second = qt; }
    }
  }

  coral::TableDescription nd;
  nd.setName(name);
  for (const auto& c : cols) nd.insertColumn(c.first, c.second);
  std::vector<std::string> uniq;
  if (name == "HVS_NODE") uniq = {"NODE_ID", "NODE_NAME"};
  else if (name == "HVS_TAG2NODE") uniq = {"TAG_NAME", "TAG_ID"};
  else if (name.size() > 5 && name.compare(name.size() - 5, 5, "_DATA") == 0)
    for (const auto& c : cols) if (c.first == name + "_ID") uniq = {c.first};
  for (const auto& u : uniq) nd.setUniqueConstraint(u);
  coral::ITable& tt = tsch.createTable(nd);

  coral::AttributeList buf;
  tt.dataEditor().rowBuffer(buf);
  std::unique_ptr<coral::IBulkOperation> bulk(tt.dataEditor().bulkInsert(buf, 5000));
  long long n = 0;
  for (; have; have = cur.next()) {
    const coral::AttributeList& row = cur.currentRow();
    for (size_t i = 0; i < cols.size(); ++i) {
      if (row[i].isNull()) { buf[i].setNull(true); continue; }
      buf[i].setNull(false);
      if (cols[i].second == "date") {
        const std::string& s = row[i].data<std::string>();   // YYYY-MM-DD
        if (s.size() != 10) throw std::runtime_error(name + "." + cols[i].first + ": unexpected date string '" + s + "'");
        buf[i].data<coral::Date>() = coral::Date(std::atoi(s.substr(0, 4).c_str()), std::atoi(s.substr(5, 2).c_str()), std::atoi(s.substr(8, 2).c_str()));
      } else {
        if (row[i].specification().type() != buf[i].specification().type())
          throw std::runtime_error(name + "." + cols[i].first + ": source type " + row[i].specification().typeName() +
                                   " differs from target type " + buf[i].specification().typeName());
        buf[i].fastCopy(row[i]);
      }
    }
    bulk->processNextIteration();
    ++n;
  }
  bulk->flush();
  bulk.reset();
  q.reset();
  tgt.transaction().commit();
  r.target = n;
  r.what = "copied" + (retyped.empty() ? std::string() : " (typed by query:" + retyped + ")");
  r.ok = (r.target == r.source);
  return r;
}

// ---------------------------------------------------------------- deep verification
template <class T> void raw(std::string& s, const T& v) { s.append(reinterpret_cast<const char*>(&v), sizeof(T)); }

void serialise(std::string& s, const coral::Attribute& a) {
  if (a.isNull()) { s += "\x01N"; return; }
  s += "\x02";
  const std::type_info& t = a.specification().type();
  if (t == typeid(std::string)) { const std::string& v = a.data<std::string>(); raw(s, v.size()); s += v; }
  else if (t == typeid(bool)) raw(s, a.data<bool>());
  else if (t == typeid(char)) raw(s, a.data<char>());
  else if (t == typeid(unsigned char)) raw(s, a.data<unsigned char>());
  else if (t == typeid(short)) raw(s, a.data<short>());
  else if (t == typeid(unsigned short)) raw(s, a.data<unsigned short>());
  else if (t == typeid(int)) raw(s, a.data<int>());
  else if (t == typeid(unsigned int)) raw(s, a.data<unsigned int>());
  else if (t == typeid(long)) raw(s, a.data<long>());
  else if (t == typeid(unsigned long)) raw(s, a.data<unsigned long>());
  else if (t == typeid(long long)) raw(s, a.data<long long>());
  else if (t == typeid(unsigned long long)) raw(s, a.data<unsigned long long>());
  else if (t == typeid(float)) raw(s, a.data<float>());
  else if (t == typeid(double)) raw(s, a.data<double>());
  else if (t == typeid(coral::Date)) { const coral::Date& d = a.data<coral::Date>(); raw(s, d.year()); raw(s, d.month()); raw(s, d.day()); }
  else if (t == typeid(coral::Blob)) { const coral::Blob& b = a.data<coral::Blob>(); raw(s, b.size()); s.append(static_cast<const char*>(b.startingAddress()), b.size()); }
  else throw std::runtime_error("column type " + a.specification().typeName() + " is not handled by the comparison");
}

// all columns with table-qualified names, as RDBRecordset does; DATE columns as YYYY-MM-DD on both sides
void fetch(coral::ISchema& sch, const std::string& name, const Columns& cols, bool isSource, std::vector<std::string>& types, std::vector<std::string>& rows) {
  std::unique_ptr<coral::IQuery> q(sch.tableHandle(name).newQuery());
  for (const auto& c : cols) {
    if (c.second == "date" && isSource) { q->addToOutputList("TO_CHAR(" + name + "." + c.first + ",'YYYY-MM-DD')", c.first); q->defineOutputType(c.first, "string"); }
    else q->addToOutputList(name + "." + c.first);
  }
  q->setRowCacheSize(20000);
  coral::ICursor& cur = q->execute();
  while (cur.next()) {
    const coral::AttributeList& row = cur.currentRow();
    if (types.empty()) for (size_t i = 0; i < cols.size(); ++i) types.push_back(cols[i].second == "date" ? "date" : row[i].specification().typeName());
    std::string s;
    for (size_t i = 0; i < cols.size(); ++i) {
      if (cols[i].second == "date" && !row[i].isNull()) {
        char b[16]; int y, m, d;
        if (isSource) { const std::string& v = row[i].data<std::string>(); y = std::atoi(v.substr(0, 4).c_str()); m = std::atoi(v.substr(5, 2).c_str()); d = std::atoi(v.substr(8, 2).c_str()); }
        else { const coral::Date& v = row[i].data<coral::Date>(); y = v.year(); m = v.month(); d = v.day(); }
        std::snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, d); s += "\x02"; s += b;
      } else serialise(s, row[i]);
    }
    rows.push_back(std::move(s));
  }
}

Result deepTable(coral::ISchema& ssch, coral::ISessionProxy& tgt, const std::string& name) {
  Result r;
  Columns cols = describe(ssch.tableHandle(name));
  std::vector<std::string> ts, tt, rs, rt;
  fetch(ssch, name, cols, true, ts, rs);
  r.source = rs.size();
  tgt.transaction().start(true);
  coral::ISchema& tsch = tgt.nominalSchema();
  if (!tsch.existsTable(name)) { tgt.transaction().commit(); r.what = "MISSING"; return r; }
  Columns tcols = describe(tsch.tableHandle(name));
  bool sameNames = tcols.size() == cols.size();
  for (size_t i = 0; sameNames && i < cols.size(); ++i) sameNames = (tcols[i].first == cols[i].first);
  if (!sameNames) { tgt.transaction().commit(); r.what = "COLUMN NAMES DIFFER"; return r; }
  for (size_t i = 0; i < cols.size(); ++i) if (tcols[i].second == "date") cols[i].second = "date";
  fetch(tsch, name, cols, false, tt, rt);
  tgt.transaction().commit();
  r.target = rt.size();
  std::string typeDiff;
  if (!rs.empty() && !rt.empty()) for (size_t i = 0; i < cols.size(); ++i) if (ts[i] != tt[i]) typeDiff += " " + cols[i].first + ":" + ts[i] + "/" + tt[i];
  std::sort(rs.begin(), rs.end()); std::sort(rt.begin(), rt.end());
  const bool same = (rs == rt);
  r.ok = same && typeDiff.empty();
  r.what = std::string(same ? "rows identical" : "ROWS DIFFER") + (typeDiff.empty() ? ", types identical" : ", TYPES DIFFER (source/target):" + typeDiff)
           + " (" + std::to_string(cols.size()) + " columns)";
  return r;
}

}  // namespace

int main(int argc, char** argv) {
  std::string target, source = "frontier://ATLF/()/ATLASDD", only;
  bool verifyOnly = false, deep = false;
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--verify-only") verifyOnly = true;
    else if (a == "--verify-deep") deep = true;
    else if (a == "--source" && i + 1 < argc) source = argv[++i];
    else if (a == "--tables" && i + 1 < argc) only = argv[++i];
    else if (target.empty() && a[0] != '-') target = a;
    else { std::cerr << "usage: geomdb_frontier2sqlite <target sqlite file> [--verify-only | --verify-deep] [--source <conn>] [--tables A,B,...]\n"; return 2; }
  }
  if (target.empty()) { std::cerr << "no target file given\n"; return 2; }
  const bool readOnly = verifyOnly || deep;
  size_t bad = 0;
  try {
    coral::ConnectionService svc;
    std::unique_ptr<coral::ISessionProxy> src(svc.connect(source, coral::ReadOnly));
    std::unique_ptr<coral::ISessionProxy> tgt(svc.connect("sqlite_file:" + target, readOnly ? coral::ReadOnly : coral::Update));
    src->transaction().start(true);
    coral::ISchema& ssch = src->nominalSchema();
    std::set<std::string> all = ssch.listTables();
    std::vector<std::string> tables(all.begin(), all.end());
    std::cout << "source " << source << ": " << tables.size() << " tables; mode " << (deep ? "verify-deep" : verifyOnly ? "verify-only" : "copy") << std::endl;
    if (!only.empty()) {
      std::vector<std::string> sel; std::stringstream ss(only); std::string t;
      while (std::getline(ss, t, ',')) if (all.count(t)) sel.push_back(t);
      tables = sel;
    }
    const std::time_t t0 = std::time(nullptr);
    long long rows = 0; size_t k = 0;
    for (const std::string& name : tables) {
      Result r;
      try { r = deep ? deepTable(ssch, *tgt, name) : copyTable(ssch, *tgt, name, verifyOnly); }
      catch (const std::exception& e) {
        try { if (tgt->transaction().isActive()) tgt->transaction().rollback(); } catch (...) {}
        r.what = std::string("FAILED ") + e.what();
        r.ok = false;
      }
      const bool ok = r.ok && r.source >= 0 && r.source == r.target;
      if (!ok) ++bad; else rows += r.target;
      std::cout << ++k << "/" << tables.size() << " " << name << " source " << r.source << " target " << r.target << " " << r.what
                << (ok ? "" : "   <-- NOT OK") << std::endl;
    }
    src->transaction().commit();
    std::cout << "SUMMARY mode " << (deep ? "verify-deep" : verifyOnly ? "verify-only" : "copy") << " tables " << tables.size() << " ok " << tables.size() - bad
              << " bad " << bad << " rows " << rows << " seconds " << std::time(nullptr) - t0 << std::endl;
  } catch (const std::exception& e) {
    std::cout << "FATAL " << e.what() << std::endl;
    return 3;
  }
  return bad ? 1 : 0;
}
