# cmsDriver customisation for jobs that read their conditions from a local SQLite file, without network
# (CMS_LOCAL_CONDITIONS=1 in cms/run_cms.sh, config/site/offline):
#   --conditions <global tag>,sqlite_file:<path> --customise HepMCTools/Relabel/offline_customise.localConditions
# cmsDriver gives the global tag source that file as its database. Some steps have further conditions sources with a
# database address of their own (in this chain: l1ugmtdb in the DIGI-L1-HLT step, one L1 muon tag from Frontier). They are
# pointed at the global tag's database here, so the file must hold their tags too. A tag that is not in the file stops the
# step at once with an exception that names it. No tag, record or label is changed.
# (The function is not called `customise`: cmsDriver refuses two customisation functions of the same name in one step,
# and step 1 already has hepmc_customise.customise.)
import FWCore.ParameterSet.Config as cms


def localConditions(process):
    connect = process.GlobalTag.connect.value()
    for name, source in process.es_sources_().items():
        if source.type_() != "PoolDBESSource":
            continue
        if name != "GlobalTag":
            source.connect = cms.string(connect)
        for entry in getattr(source, "toGet", []):   # records that name a database of their own
            if hasattr(entry, "connect"):
                entry.connect = cms.string(connect)
    return process
