// gen_hepmc.cc -- Pythia8 -> HepMC3 (and HepMC2-ASCII) event generator.
//
// One program, one card file, one seed => one byte-identical event file that is
// fed to BOTH the ATLAS (Athena) and CMS (CMSSW) full simulation chains.
//
// Usage:
//   gen_hepmc <card.cmnd> <seed> <nevents> <output_basename>
// Produces:
//   <output_basename>.hepmc3   HepMC3 ASCII  (Athena >= 22, CMSSW >= 14 HepMC3 reader)
//   <output_basename>.hepmc2   HepMC2 IO_GenEvent ASCII (legacy readers, e.g. CMSSW MCFileSource)
//   <output_basename>.json     provenance: Pythia version, card, seed, xsec, N
//
// Particle gun: a card with "Gun:pdg = <id>" (plus Gun:ptMin, Gun:ptMax [GeV, flat in log pT], Gun:etaMax [flat in eta],
// Gun:nPerEvent, Gun:randomCharge) produces single-particle events instead of running a Pythia process. The event has
// the two beam protons (status 4) entering one vertex at the origin and the gun particle(s) (status 1) leaving it, so
// the readers of both experiments accept it; random numbers come from Pythia's generator, seeded as for a process.
//
// Dropped events (counted in the .json; neither experiment ever sees them):
//   dropped_malformed       a decayed hadron with ANY parton daughter (quarkonium -> ggg, -> gamma g g, ...), or a record
//                           inconsistency. Athena's FixHepMC removes partons that have a hadron mother together with
//                           everything hadronised from them, so ATLAS would simulate a truncated event (~6 per 100k).
//                           Of these, dropped_mixed_partonic counts the decays with partons AND other daughters.
//   dropped_ep_violation    final state not conserving energy-momentum with the beams by > 1 GeV (guard; none seen).
// GEN_LEGACY_SEP2026=1 restores the behaviour before October 2026 (only parton-ONLY decays dropped, no conservation
// guard), to regenerate byte-identically the samples made then (scripts/compare_events.py does this by itself).
#include "Pythia8/Pythia.h"
#include "Pythia8Plugins/HepMC3.h"
#include "HepMC3/WriterAscii.h"
#include "HepMC3/WriterAsciiHepMC2.h"
#include "HepMC3/GenEvent.h"
#include "HepMC3/Version.h"
#include "HepMC3/GenParticle.h"
#include "HepMC3/GenVertex.h"
#include "HepMC3/GenRunInfo.h"
#include "HepMC3/GenCrossSection.h"
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <sstream>
#include <string>

// "Gun:key = value" lines of the card (comments after '!' ignored); everything else is for Pythia.
static std::map<std::string, std::string> gunSettings(const std::string& card) {
  std::map<std::string, std::string> g; std::ifstream f(card); std::string line;
  while (std::getline(f, line)) {
    line = line.substr(0, line.find('!')); auto eq = line.find('=');
    if (line.find("Gun:") == std::string::npos || eq == std::string::npos) continue;
    auto trim = [](std::string x) { auto a = x.find_first_not_of(" \t"), b = x.find_last_not_of(" \t\r"); return a == std::string::npos ? std::string() : x.substr(a, b - a + 1); };
    g[trim(line.substr(0, eq))] = trim(line.substr(eq + 1));
  }
  return g;
}

int main(int argc, char** argv) {
  if (argc != 5) {
    std::cerr << "usage: " << argv[0] << " <card.cmnd> <seed> <nevents> <output_basename>\n";
    return 2;
  }
  const std::string card = argv[1];
  const int seed = std::stoi(argv[2]);
  const int nev = std::stoi(argv[3]);
  const std::string base = argv[4];

  const auto gun = gunSettings(card);
  const bool isGun = gun.count("Gun:pdg") > 0;
  const bool legacy = std::getenv("GEN_LEGACY_SEP2026") != nullptr;
  const bool epCheck = !isGun && !legacy;

  Pythia8::Pythia pythia;
  if (!isGun) pythia.readFile(card);
  else {   // Pythia only provides particle data and the random-number generator
    std::ifstream f(card); std::string line;
    while (std::getline(f, line)) if (line.find("Gun:") == std::string::npos) pythia.readString(line);
    pythia.readString("ProcessLevel:all = off");
  }
  // Seed is a command-line argument so the card is process-only and the seed is explicit provenance.
  pythia.readString("Random:setSeed = on");
  pythia.readString("Random:seed = " + std::to_string(seed));
  pythia.readString("Main:numberOfEvents = " + std::to_string(nev));
  if (!pythia.init()) { std::cerr << "Pythia init failed\n"; return 1; }

  Pythia8::Pythia8ToHepMC toHepMC;
  toHepMC.set_print_inconsistency(true);
  toHepMC.set_store_pdf(true);
  toHepMC.set_store_proc(true);
  toHepMC.set_store_xsec(true);

  HepMC3::WriterAscii w3(base + ".hepmc3");
  HepMC3::WriterAsciiHepMC2 w2(base + ".hepmc2");

  int nGood = 0, nBad = 0, nMixed = 0, nEP = 0; double maxImbalance = 0.;
  if (isGun) {
    auto num = [&](const char* k, double def) { auto it = gun.find(k); return it == gun.end() ? def : std::stod(it->second); };
    const int pdg = (int)num("Gun:pdg", 0); const double ptMin = num("Gun:ptMin", 1.), ptMax = num("Gun:ptMax", 100.), etaMax = num("Gun:etaMax", 2.5);
    const int nPer = (int)num("Gun:nPerEvent", 1); const bool randomCharge = !gun.count("Gun:randomCharge") || gun.at("Gun:randomCharge") != "off";
    const double eBeam = 0.5 * pythia.settings.parm("Beams:eCM"), mP = pythia.particleData.m0(2212), pzBeam = std::sqrt(eBeam * eBeam - mP * mP);
    auto run = std::make_shared<HepMC3::GenRunInfo>(); run->set_weight_names({"Weight"});
    for (int i = 0; i < nev; ++i) {
      HepMC3::GenEvent ev(run, HepMC3::Units::GEV, HepMC3::Units::MM);
      auto b1 = std::make_shared<HepMC3::GenParticle>(HepMC3::FourVector(0, 0,  pzBeam, eBeam), 2212, 4);
      auto b2 = std::make_shared<HepMC3::GenParticle>(HepMC3::FourVector(0, 0, -pzBeam, eBeam), 2212, 4);
      auto v = std::make_shared<HepMC3::GenVertex>(HepMC3::FourVector(0, 0, 0, 0)); v->add_particle_in(b1); v->add_particle_in(b2);
      for (int k = 0; k < nPer; ++k) {
        const double pt = ptMin * std::pow(ptMax / ptMin, pythia.rndm.flat()), eta = etaMax * (2. * pythia.rndm.flat() - 1.), phi = M_PI * (2. * pythia.rndm.flat() - 1.);
        int id = pdg; if (randomCharge && pythia.particleData.hasAnti(pdg) && pythia.rndm.flat() < 0.5) id = -pdg;
        const double m = pythia.particleData.m0(id), px = pt * std::cos(phi), py = pt * std::sin(phi), pz = pt * std::sinh(eta);
        v->add_particle_out(std::make_shared<HepMC3::GenParticle>(HepMC3::FourVector(px, py, pz, std::sqrt(px * px + py * py + pz * pz + m * m)), id, 1));
      }
      ev.add_vertex(v); ev.weights() = {1.0};
      auto xs = std::make_shared<HepMC3::GenCrossSection>(); ev.add_attribute("GenCrossSection", xs); xs->set_cross_section(1.0, 0.0);
      ev.set_event_number(i + 1);
      w3.write_event(ev); w2.write_event(ev); ++nGood;
    }
  }
  for (int i = 0; !isGun && i < nev; ++i) {
    if (!pythia.next()) { std::cerr << "event " << i << " failed, retrying\n"; --i; continue; }
    HepMC3::GenEvent ev(HepMC3::Units::GEV, HepMC3::Units::MM);
    toHepMC.fill_next_event(pythia, &ev);
    // Record sanity. (a) Every decayed (status 2) particle must have a decay vertex with daughters and every stable
    // (status 1) particle none. (b) A decayed particle must not have parton daughters (quarkonium -> ggg, ~2 per 1000
    // ttbar events; Upsilon -> gamma g g, ~6 per 100k events): Athena's FixHepMC strips partons that have a hadron
    // mother. With parton-only daughters that leaves a status-2 particle without a decay vertex, which TestHepMC rejects
    // (and Gen_tf then runs off the end of the input); with mixed daughters the hadrons from the stripped partons are
    // lost and ATLAS simulates a truncated event. Drop such events here so that both experiments see exactly the same,
    // well-formed sample; count them in events.json.
    bool bad = false, mixed = false;
    for (auto& p : ev.particles()) {
      if (p->status() == 1 && p->end_vertex()) { bad = true; break; }
      if (p->status() != 2) continue;
      if (!p->end_vertex() || p->end_vertex()->particles_out().empty()) { bad = true; break; }
      int nPartons = 0, nDau = 0;
      for (auto& d : p->end_vertex()->particles_out()) { int a = std::abs(d->pid()); ++nDau; if (a <= 8 || a == 21) ++nPartons; }
      if (nPartons == nDau) { bad = true; break; }
      if (nPartons > 0 && !legacy) { bad = true; mixed = true; break; }
    }
    if (mixed) ++nMixed;
    if (bad) { ++nBad; std::cerr << "dropping malformed event (decayed particle without daughters or with parton daughters), " << nBad << " so far\n"; --i; continue; }
    // (c) energy-momentum conservation of the final state against the beams, as both experiments will read it
    double d[4] = {0, 0, 0, 0};
    for (auto& p : ev.particles()) {
      const double sgn = p->status() == 1 ? 1. : (p->status() == 4 ? -1. : 0.); if (sgn == 0.) continue;
      d[0] += sgn * p->momentum().px(); d[1] += sgn * p->momentum().py(); d[2] += sgn * p->momentum().pz(); d[3] += sgn * p->momentum().e();
    }
    const double imb = std::max(std::max(std::abs(d[0]), std::abs(d[1])), std::max(std::abs(d[2]), std::abs(d[3])));
    if (epCheck && imb > 1.0) { ++nEP; std::cerr << "dropping event violating energy-momentum conservation by " << imb << " GeV, " << nEP << " so far\n"; --i; continue; }
    maxImbalance = std::max(maxImbalance, imb);
    ev.set_event_number(i + 1);            // 1-based, contiguous, same number in both experiments' outputs
    w3.write_event(ev);
    w2.write_event(ev);
    ++nGood;
    if ((i + 1) % 100 == 0) std::cerr << "generated " << i + 1 << " events\n";
  }
  w3.close(); w2.close();
  pythia.stat();

  std::ofstream js(base + ".json");
  js << "{\n"
     << "  \"generator\": \"Pythia8\",\n"
     << "  \"pythia_version\": \"" << PYTHIA_VERSION << "\",\n"
     << "  \"hepmc3_version\": \"" << HEPMC3_VERSION << "\",\n"
     << "  \"card\": \"" << card << "\",\n"
     << "  \"seed\": " << seed << ",\n"
     << "  \"nevents\": " << nGood << ",\n"
     << "  \"mode\": \"" << (isGun ? "gun" : "pythia") << "\",\n"
     << "  \"dropped_malformed\": " << nBad << ",\n"
     << "  \"dropped_mixed_partonic\": " << nMixed << ",\n"
     << "  \"dropped_ep_violation\": " << nEP << ",\n"
     << "  \"ep_check\": " << (epCheck ? "true" : "false") << ",\n"
     << "  \"max_ep_imbalance_gev\": " << maxImbalance << ",\n"
     << "  \"sigma_gen_mb\": " << pythia.info.sigmaGen() << ",\n"
     << "  \"sigma_err_mb\": " << pythia.info.sigmaErr() << ",\n"
     << "  \"weight_sum\": " << pythia.info.weightSum() << "\n"
     << "}\n";
  std::cout << "wrote " << nGood << " events to " << base << ".hepmc3 / .hepmc2\n";
  return 0;
}
