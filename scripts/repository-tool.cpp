// Portable C++17 entry point for repository release automation.
//
// The tool deliberately uses the distribution's curl, dpkg-deb and
// sha256sum helpers rather than embedding an HTTP, Debian or OpenPGP stack.
// This keeps the executable small and makes it usable on GitHub's Ubuntu
// runners as well as ordinary Debian-based development systems.
#include "apt-index-history.hpp"
#include "record.hpp"
#include <ctime>
#include <map>
#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <infiltratr/core.h>
#include <infiltratr/escape.h>
#include <infiltratr/posix.h>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>
#include <cctype>
#include <regex>
#include <iomanip>
#include <stdexcept>
#include <utility>

namespace fs = std::filesystem;

static std::string quote(const std::string& value) {
  std::string result = "'";
  for (char c : value) result += (c == '\'') ? "'\\''" : std::string(1, c);
  return result + "'";
}

static std::string github_headers() {
  std::string headers =
      "-H 'Accept: application/vnd.github+json' "
      "-H 'User-Agent: Infiltrator-Repository' "
      "-H 'X-GitHub-Api-Version: 2022-11-28'";
  if (const char* token = std::getenv("GITHUB_TOKEN"); token && *token)
    headers += " -H \"Authorization: Bearer $GITHUB_TOKEN\"";
  return headers;
}

// Release binary downloads use the GitHub asset API if both public mirror and
// browser_download_url encounter an upstream gateway error. Unlike list JSON,
// the endpoint must request octet-stream. The downloaded bytes are always
// checked against the immutable release asset SHA-256 before publication.
static std::string github_asset_headers() {
  std::string headers =
      "-H 'Accept: application/octet-stream' "
      "-H 'User-Agent: Infiltrator-Repository' "
      "-H 'X-GitHub-Api-Version: 2022-11-28'";
  if (const char* token = std::getenv("GITHUB_TOKEN"); token && *token)
    headers += " -H \"Authorization: Bearer $GITHUB_TOKEN\"";
  return headers;
}

static int run(const std::string& command) {
  std::cout << "+ " << command << '\n';
  return std::system(command.c_str());
}

static std::string read(const fs::path& path) {
  std::ifstream input(path, std::ios::binary);
  if (!input) throw std::runtime_error("unable to read " + path.string());
  return {std::istreambuf_iterator<char>(input), {}};
}

// Each invocation owns its scratch state. mkdtemp atomically creates a
// mode-0700 directory; exceptions cannot strand a signing key in the checkout.
class PrivateDirectory {
 public:
  explicit PrivateDirectory(const char* prefix) {
    auto pattern = (fs::temp_directory_path() / (std::string(prefix) + "-XXXXXX")).string();
    std::vector<char> buffer(pattern.begin(), pattern.end());
    buffer.push_back('\0');
    const char* created = ::mkdtemp(buffer.data());
    if (!created) throw std::runtime_error("unable to create private temporary directory");
    path_ = created;
  }
  PrivateDirectory(const PrivateDirectory&) = delete;
  PrivateDirectory& operator=(const PrivateDirectory&) = delete;
  ~PrivateDirectory() {
    std::error_code ignored;
    fs::remove_all(path_, ignored);
  }
  const fs::path& path() const noexcept { return path_; }
 private:
  fs::path path_;
};

static std::string command_output(const std::string& command) {
  PrivateDirectory temporary("repository-command");
  const fs::path output = temporary.path() / "stdout";
  if (run(command + " > " + quote(output.string()))) throw std::runtime_error("command failed");
  auto value = read(output);
  return value;
}

static std::string trim_eol(const std::string& value) {
  std::vector<char> buffer(value.begin(), value.end());
  buffer.push_back('\0');
  infiltratr_trim_line_end(buffer.data());
  return std::string(buffer.data());
}

static std::string common_escape(
    const std::string& value,
    bool (*encoder)(const char*, char*, size_t, size_t*)) {
  size_t required = 0;
  if (!encoder(value.c_str(), nullptr, 0, &required) || required == 0)
    throw std::runtime_error("COMMON output escaping measurement failed");
  std::vector<char> buffer(required);
  if (!encoder(value.c_str(), buffer.data(), buffer.size(), nullptr))
    throw std::runtime_error("COMMON output escaping failed");
  return std::string(buffer.data());
}

static std::string url_encode_component(const std::string& value) {
  return common_escape(value, infiltratr_escape_uri_component);
}

static void write(const fs::path& path, const std::string& value) {
  const int error = infiltratr_atomic_file_write_bytes(
      path.c_str(), INFILTRATR_ATOMIC_FILE_PRESERVE_PERMISSIONS,
      value.data(), value.size());
  if (error != 0)
    throw std::runtime_error("COMMON atomic write failed for " + path.string() +
                             ": " + std::strerror(error));
}

static std::string digest(const fs::path& file) {
  PrivateDirectory temporary("repository-digest");
  const fs::path output = temporary.path() / "sha256";
  if (run("sha256sum " + quote(file.string()) + " > " + quote(output.string())))
    throw std::runtime_error("sha256sum failed for " + file.string());
  std::istringstream line(read(output));
  std::string value;
  line >> value;
  return value;
}

static void check_deb(const fs::path& file, const std::string& version,
                      const std::string& expected_package = "intune-zabbix-bridge",
                      const std::string& expected_architecture = "all") {
  PrivateDirectory temporary("repository-deb-check");
  for (const auto& field : {"Package", "Version", "Architecture"}) {
    const fs::path out = temporary.path() / field;
    if (run("dpkg-deb --field " + quote(file.string()) + " " + field +
            " > " + quote(out.string())))
      throw std::runtime_error("dpkg-deb failed for " + file.string());
    const auto value = read(out);
    const std::string field_name(field);
    const std::string expected = field_name == "Package" ? expected_package :
      field_name == "Version" ? version : expected_architecture;
    if (value != expected + "\n" && value != expected + "\r\n")
      throw std::runtime_error("unexpected DEB " + std::string(field) + " in " + file.string());
  }
}

static std::string json_escape(const std::string& value) {
    return common_escape(value, infiltratr_escape_json);
  }

// Access the original fields directly, preserving literal backslashes and UTF-8.
using Record = records::Value;
static std::string optional_text(const Record& row, const std::string& key,
                                 const std::string& fallback = {}) {
    const auto it = row.fields.find(key);
    if (it == row.fields.end() || it->second.type == Record::Null) return fallback;
    const auto& text = it->second.text();
    records::require(text.find('\0') == std::string::npos, "Invalid text in " + key);
    return text;
}

static bool flag_set(const Record& row, const std::string& key) {
    auto it = row.fields.find(key);
    return it != row.fields.end() && it->second.type != Record::Null && it->second.flag();
}

static std::string asset_number(const Record& asset) {
    const auto it = asset.fields.find("id");
    if (it == asset.fields.end() || it->second.type == Record::Null) return {};
    return std::to_string(it->second.count());
}

static std::string published_at(const Record& release) {
    return optional_text(release, "published_at", optional_text(release, "created_at"));
}

static std::vector<const Record*> eligible_releases(const Record& list) {
    std::vector<const Record*> selected;
    for (const auto& item : list.array()) {
        records::require(item.type == Record::Object, "Expected a release object");
        if (!flag_set(item, "draft") && !flag_set(item, "prerelease"))
            selected.push_back(&item);
    }
    std::stable_sort(selected.begin(), selected.end(), [](const Record* a, const Record* b) {
        return published_at(*a) < published_at(*b);
    });
    std::reverse(selected.begin(), selected.end());
    if (selected.size() > 5) selected.resize(5);
    return selected;
}

static const Record* single_asset(const Record& assets, const std::regex& pattern) {
    const Record* found = nullptr;
    for (const auto& item : assets.array()) {
        if (!std::regex_search(item.at("name").line(), pattern)) continue;
        if (found) return nullptr;
        found = &item;
    }
    return found;
}

  static std::string deb_field(const fs::path& file, const std::string& field, bool optional = false) {
    PrivateDirectory temporary("repository-deb-field");
    const fs::path out = temporary.path() / "value";
    const int status = run("dpkg-deb --field " + quote(file.string()) + " " + field + " > " + quote(out.string()));
    if (status) {
      if (optional) return {};
      throw std::runtime_error("unable to read DEB field " + field);
    }
    auto value = read(out);
    return trim_eol(value);
  }

static void check_deb_expected(const fs::path& file,
                               const std::string& expected_version,
                               const std::string& expected_package_regex,
                               const std::string& expected_architecture) {
  const auto package = deb_field(file, "Package");
  try {
    if (!std::regex_match(package, std::regex(expected_package_regex)))
      throw std::runtime_error("unexpected DEB Package in " + file.string() + ": " + package);
  } catch (const std::regex_error&) {
    throw std::runtime_error("invalid expected package regex: " + expected_package_regex);
  }
  check_deb(file, expected_version, package, expected_architecture);
}

static std::string release_version(const std::string& tag) {
  if (tag.size() < 2 || tag.front() != 'v' ||
      tag.find_first_of("/\\\r\n") != std::string::npos)
    throw std::runtime_error("release tag is not a canonical v<version> identity: " + tag);
  return tag.substr(1);
}

static std::string package_version_from_identity(const std::string& release_tag,
                                                 const std::string& asset,
                                                 const std::string& version_regex) {
  if (version_regex.empty()) return release_version(release_tag);
  try {
    const std::regex rx(version_regex);
    std::smatch match;
    if (!std::regex_match(asset, match, rx) || match.size() != 2 ||
        match[1].str().empty())
      throw std::runtime_error("asset filename does not provide exactly one package version: " + asset);
    const auto version = match[1].str();
    if (version.find_first_of("/\\\r\n") != std::string::npos)
      throw std::runtime_error("asset-derived package version is unsafe: " + version);
    return version;
  } catch (const std::regex_error&) {
    throw std::runtime_error("invalid asset package-version regex: " + version_regex);
  }
}

static bool newer(const std::string& left, const std::string& right) {
    const int status = run("dpkg --compare-versions " + quote(left) + " gt " + quote(right));
    return status == 0;
  }

struct Package {
    fs::path path;
    std::string version;
    std::string release_tag, release_url, published;
    std::string asset, sha;
  };

static std::vector<Package> local_packages(const fs::path& root, const std::string& glob) {
    const auto slash = glob.find_last_of('/');
    const fs::path directory = root / (slash == std::string::npos ? "." : glob.substr(0, slash));
    const std::string pattern = slash == std::string::npos ? glob : glob.substr(slash + 1);
    std::string expression = "^";
    for (char c : pattern) {
      if (c == '*') expression += ".*";
      else if (c == '.') expression += "\\.";
      else if (std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '-') expression += c;
      else expression += "\\" + std::string(1, c);
    }
    expression += "$";
    std::regex rx(expression);
    std::vector<Package> result;
    if (!fs::exists(directory)) return result;
    for (const auto& entry : fs::directory_iterator(directory))
      if (fs::is_regular_file(entry) && std::regex_match(entry.path().filename().string(), rx))
        result.push_back({entry.path(), deb_field(entry.path(), "Version"), "", "", "", entry.path().filename().string(), ""});
    std::sort(result.begin(), result.end(), [](const Package& a, const Package& b) { return newer(a.version, b.version); });
    // Retention must happen before publication: dpkg-scanpackages indexes every
    // DEB copied into the pool, not merely the five versions listed in JSON.
    if (result.size() > 5) result.resize(5);
    return result;
  }

static std::string metadata_json(const Package& package, const std::string& id,
                                   const std::string& name, const std::string& repo,
                                   const std::string& owner, const std::string& category,
                                   const std::string& description) {
    const auto field = [&](const std::string& key, bool optional = false) {
      return deb_field(package.path, key, optional);
    };
    std::ostringstream out;
    out << "{\"id\":\"" << json_escape(id) << "\",\"name\":\"" << json_escape(name)
        << "\",\"repo\":\"" << json_escape(repo) << "\",\"category\":\"" << json_escape(category)
        << "\",\"description\":\"" << json_escape(description) << "\",\"package\":\"" << json_escape(field("Package"))
        << "\",\"version\":\"" << json_escape(package.version) << "\",\"architecture\":\"" << json_escape(field("Architecture"))
        << "\",\"depends\":\"" << json_escape(field("Depends", true)) << "\",\"homepage\":\"" << json_escape(field("Homepage", true))
        << "\",\"section\":\"" << json_escape(field("Section", true)) << "\",\"maintainer\":\"" << json_escape(field("Maintainer", true))
        << "\",\"package_description\":\"" << json_escape(field("Description", true).substr(0, field("Description", true).find('\n')))
        << "\",\"installed_size_kib\":\"" << json_escape(field("Installed-Size", true)) << "\",\"asset\":\"" << json_escape(package.asset)
        << "\",\"download_size\":" << fs::file_size(package.path) << ",\"sha256\":\"" << package.sha
        << "\",\"release_tag\":\"" << json_escape(package.release_tag.empty() ? "v" + package.version : package.release_tag)
        << "\",\"release_url\":\"" << json_escape(package.release_url.empty() ? "https://github.com/" + owner + "/" + repo + "/releases/tag/v" + package.version : package.release_url)
        << "\",\"published_at\":\"" << json_escape(package.published) << "\"}";
    return out.str();
}

static std::string base64(const std::string& input) {
  static constexpr char table[] =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  std::string output;
  int val = 0, bits = -6;
  for (unsigned char c : input) {
    val = (val << 8) + c; bits += 8;
    while (bits >= 0) { output += table[(val >> bits) & 0x3f]; bits -= 6; }
  }
  if (bits > -6) output += table[((val << 8) >> (bits + 8)) & 0x3f];
  while (output.size() % 4) output += '=';
  return output;
}

static void fetch_public_intune_export(const fs::path& root) {
  const std::string package = "intune-zabbix-bridge";
  const std::string manifest_url =
      "https://infiltrator-projects.github.io/Intune-Zabbix-Bridge/manifest.json";
  const fs::path manifest = root / ".intune-public-manifest.json";
  if (run("curl -fsSL --retry 2 --max-time 30 " + quote(manifest_url) +
          " -o " + quote(manifest.string()))) {
    fs::remove(manifest);
    std::cout << "Intune public export unavailable; retaining verified local history\n";
    return;
  }

  const auto entry = records::load(manifest.string());
  fs::remove(manifest);
  const auto& manifest_package = entry.at("package").line();
  const auto& version = entry.at("version").line();
  const auto& filename = entry.at("filename").line();
  auto expected = entry.at("sha256").line();
  std::transform(expected.begin(), expected.end(), expected.begin(),
                 [](unsigned char c) { return static_cast<char>(std::tolower(c)); });

  if (manifest_package != package || version.empty() ||
      version.find_first_of("/\\\r\n") != std::string::npos ||
      filename != package + "_" + version + "_all.deb" ||
      expected.size() != 64 ||
      !std::all_of(expected.begin(), expected.end(),
                   [](unsigned char c) { return std::isxdigit(c) != 0; }))
    throw std::runtime_error("Intune public export manifest failed validation");

  const fs::path mirror = root / "mirrored-packages";
  fs::create_directories(mirror);
  const fs::path target = mirror / filename;
  const fs::path temporary = mirror / ("." + filename + ".download");
  const std::string download_url =
      "https://infiltrator-projects.github.io/Intune-Zabbix-Bridge/" +
      url_encode_component(filename);

  if (run("curl -fsSL --retry 2 --max-time 90 " + quote(download_url) +
          " -o " + quote(temporary.string()))) {
    fs::remove(temporary);
    std::cout << "Intune public package unavailable; retaining verified local history\n";
    return;
  }

  if (digest(temporary) != expected) {
    fs::remove(temporary);
    throw std::runtime_error("Intune public export SHA-256 mismatch");
  }
  check_deb(temporary, version);

  if (fs::exists(target)) {
    if (digest(target) != expected) {
      fs::remove(temporary);
      throw std::runtime_error("refusing to replace immutable Intune mirror with different content");
    }
    fs::remove(temporary);
  } else {
    fs::rename(temporary, target);
  }
  std::cout << "Verified public Intune mirror " << filename << '\n';
}

static int materialize(const fs::path& root) {
  const fs::path mirror = root / "mirrored-packages";
  fs::create_directories(mirror);
  const std::string package = "intune-zabbix-bridge";
  const std::string seed_version = "0.7.5";
  const std::string seed_hash = "dfde41c90846e6c30daf605bc9def9ffba104d77dfe6707778db22e26ca8611b";
  for (const auto& entry : fs::directory_iterator(mirror)) {
    const auto name = entry.path().filename().string();
    if (name.rfind(package + "_", 0) != 0 ||
        name.find(".deb.b64.part-") == std::string::npos) continue;
    const auto marker = std::string("_all.deb.b64.part-00");
    if (name.size() <= marker.size() ||
        name.substr(name.size() - marker.size()) != marker) continue;
    const auto version = name.substr(package.size() + 1, name.size() - package.size() - marker.size() - 1);
    const auto base = package + "_" + version + "_all.deb";
    std::string encoded;
    std::vector<fs::path> part_paths;
    for (const auto& part : fs::directory_iterator(mirror)) {
      const auto part_name = part.path().filename().string();
      if (part_name.rfind(base + ".b64.part-", 0) == 0) part_paths.push_back(part.path());
    }
    std::sort(part_paths.begin(), part_paths.end());
    for (const auto& part : part_paths) encoded += read(part);
    encoded.erase(std::remove(encoded.begin(), encoded.end(), '\n'), encoded.end());
    // base64 decoding is delegated to the ubiquitous coreutils helper.
    const auto target = mirror / base;
    const auto encoded_file = mirror / ("." + base + ".encoded");
    write(encoded_file, encoded);
    if (run("base64 --decode " + quote(encoded_file.string()) + " > " + quote(target.string())))
      throw std::runtime_error("invalid base64 for " + base);
    fs::remove(encoded_file);
    const auto sha_file = mirror / (base + ".sha256");
    if (!fs::exists(sha_file) || read(sha_file).substr(0, 64) != digest(target))
      throw std::runtime_error("SHA-256 mismatch for " + base);
    check_deb(target, version);
  }
  // The historical seed is also checked without relying on a checked-in binary.
  const auto seed = mirror / (package + "_" + seed_version + "_all.deb");
  std::string payload;
  std::vector<fs::path> seed_parts;
  for (const auto& entry : fs::directory_iterator(mirror))
    if (entry.path().filename().string().rfind(seed.filename().string() + ".part-", 0) == 0)
      seed_parts.push_back(entry.path());
  std::sort(seed_parts.begin(), seed_parts.end());
  for (const auto& part : seed_parts) payload += read(part);
  if (!payload.empty()) {
    write(seed, payload);
    if (digest(seed) != seed_hash) throw std::runtime_error("seed mirror SHA-256 mismatch");
    check_deb(seed, seed_version);
  }
  fetch_public_intune_export(root);
  return 0;
}

static int sync_intune(const fs::path& root) {
  const std::string package = "intune-zabbix-bridge";
  const fs::path mirror = root / "mirrored-packages";
  const fs::path json = root / ".intune-release.json";
  fs::create_directories(mirror);
  const std::string api = "https://api.github.com/repos/St-Augustines-College-Kyabram/Intune-Zabbix-Bridge/releases/latest";
  if (run("curl -fsSL --retry 5 " + github_headers() + " " + quote(api) +
          " -o " + quote(json.string())))
    throw std::runtime_error("unable to read Intune release");
  const auto release = records::load(json.string());
  fs::remove(json);
  if (flag_set(release, "draft") || flag_set(release, "prerelease"))
    throw std::runtime_error("Intune release is not published");
  const auto& tag = release.at("tag_name").line();
  const std::string wanted = package + "_" + (tag.front() == 'v' ? tag.substr(1) : tag) + "_all.deb";
  const Record* selected = nullptr;
  for (const auto& candidate : release.at("assets").array()) {
    if (candidate.at("name").line() != wanted) continue;
    if (selected) throw std::runtime_error("Ambiguous Intune release");
    selected = &candidate;
  }
  if (!selected) throw std::runtime_error("Intune release has no matching DEB");
  const auto& url = selected->at("browser_download_url").line();
  const auto& digest_value = selected->at("digest").line();
  const auto asset_id = asset_number(*selected);
  if (tag.rfind("v", 0) != 0 || url.empty() ||
      digest_value.rfind("sha256:", 0) != 0)
    throw std::runtime_error("latest Intune release has no valid DEB asset");
  const auto version = tag.substr(1);
  if (version.empty() || version.find_first_of("/\\\r\n") != std::string::npos ||
      version.find('\0') != std::string::npos ||
      url.rfind("https://github.com/St-Augustines-College-Kyabram/Intune-Zabbix-Bridge/releases/download/", 0) != 0)
    throw std::runtime_error("latest Intune release contains an unsafe tag or asset URL");
  const auto filename = package + "_" + version + "_all.deb";
  const auto expected = digest_value.substr(7);
  if (expected.size() != 64 ||
      !std::all_of(expected.begin(), expected.end(),
                   [](unsigned char c) { return std::isxdigit(c) != 0; }))
    throw std::runtime_error("latest Intune release contains an invalid SHA-256 digest");
  const fs::path tmp = mirror / ("." + filename);

  // A successful mirror is immutable. Reconstruct and check it before
  // requesting the same public release again; scheduled runs must not depend
  // on GitHub's asset CDN being available for a package already mirrored.
  const fs::path saved_sha = mirror / (filename + ".sha256");
  if (fs::exists(saved_sha)) {
    if (trim_eol(read(saved_sha)) != expected)
      throw std::runtime_error("Intune release changed a previously mirrored package digest");
    std::vector<fs::path> parts;
    for (const auto& entry : fs::directory_iterator(mirror)) {
      const auto name = entry.path().filename().string();
      if (entry.is_regular_file() &&
          name.rfind(filename + ".b64.part-", 0) == 0)
        parts.push_back(entry.path());
    }
    if (!parts.empty()) {
      std::sort(parts.begin(), parts.end());
      std::string encoded;
      for (const auto& part : parts) encoded += read(part);
      const fs::path encoded_file = mirror / ("." + filename + ".encoded");
      write(encoded_file, encoded);
      const int decode_status =
          run("base64 --decode " + quote(encoded_file.string()) +
              " > " + quote(tmp.string()));
      fs::remove(encoded_file);
      if (decode_status == 0 && digest(tmp) == expected) {
        check_deb(tmp, version);
        fs::remove(tmp);
        std::cout << "Verified existing Intune mirror " << filename << '\n';
        return 0;
      }
      fs::remove(tmp);
      // Repair a corrupt or incomplete mirror only from a validated upstream
      // asset. Never treat recorded SHA-256 text alone as verification.
      std::cout << "Existing Intune mirror needs re-download: " << filename << '\n';
    }
  }

  // Try the authenticated release-assets API, then the browser/CDN URL.
  // Both routes are verified against GitHub's SHA-256 and DEB identity.
  const auto try_download = [&](const std::string& source,
                                const std::string& command) -> bool {
    fs::remove(tmp);
    if (run(command) != 0) {
      fs::remove(tmp);
      std::cout << source << " download unavailable\n";
      return false;
    }
    if (digest(tmp) != expected) {
      fs::remove(tmp);
      std::cout << source << " SHA-256 mismatch; trying next route\n";
      return false;
    }
    check_deb(tmp, version);
    return true;
  };
  const bool valid_asset_id = !asset_id.empty() && asset_id.size() <= 20 &&
      std::all_of(asset_id.begin(), asset_id.end(),
                  [](unsigned char c) { return c >= '0' && c <= '9'; });
  bool downloaded = false;
  if (valid_asset_id) {
    const std::string api_asset =
        "https://api.github.com/repos/St-Augustines-College-Kyabram/Intune-Zabbix-Bridge/releases/assets/" +
        asset_id;
    downloaded = try_download(
        "GitHub release REST API",
        "curl -fsSL --retry 2 --retry-delay 1 --connect-timeout 10 --max-time 60 " +
        github_asset_headers() + " " + quote(api_asset) +
        " -o " + quote(tmp.string()));
  }
  if (!downloaded)
    downloaded = try_download(
        "GitHub browser asset",
        "curl -fsSL --retry 2 --retry-delay 1 --connect-timeout 10 --max-time 60 " +
        quote(url) + " -o " + quote(tmp.string()));
  if (!downloaded)
    throw std::runtime_error("unable to download verified " + filename +
                             " from GitHub REST or browser release asset");

  const auto encoded = base64(read(tmp));
  fs::remove(tmp);
  const auto prefix = filename + ".b64.part-";
  for (const auto& entry : fs::directory_iterator(mirror)) {
    const auto name = entry.path().filename().string();
    if (name.rfind(prefix, 0) == 0) fs::remove(entry.path());
  }
  for (size_t offset = 0, index = 0; offset < encoded.size(); offset += 8000, ++index) {
    const auto part = mirror / (filename + ".b64.part-" + (index < 10 ? "0" : "") + std::to_string(index));
    write(part, encoded.substr(offset, 8000) + "\n");
  }
  write(mirror / (filename + ".sha256"), expected + "\n");
  std::cout << "Prepared verified public Intune mirror " << filename << '\n';
  return 0;
}

  static std::vector<Package> remote_packages(const fs::path& root, const std::string& owner,
                                              const std::string& repo, const std::string& rx_text,
                                              const std::string& expected_package_regex,
                                              const std::string& expected_architecture,
                                              const std::string& version_regex,
                                              const std::string& minimum_version = {}) {
    const fs::path json = root / (".releases-" + repo + ".json");
    const auto api = "https://api.github.com/repos/" + owner + "/" + repo + "/releases?per_page=100";
    if (run("curl -fsSL --retry 5 " + github_headers() + " " + quote(api) +
            " -o " + quote(json.string())))
      throw std::runtime_error("unable to read releases for " + repo);

    /*
     * GitHub's release-list response can briefly expose a new release before
     * its embedded assets array is populated. The dedicated assets_url is the
     * authoritative asset collection and becomes readable independently.
     *
     * API list order is not a publication-date guarantee (in particular after
     * resetting an inherited version sequence). Sort eligible releases before
     * enforcing the latest-release contract. Read each release's assets endpoint
     * before deciding whether the release contains the one primary DEB required by repository policy.
     */
    const auto releases = records::load(json.string());
    const std::regex deb_pattern(rx_text);
    std::vector<Package> packages;
    std::size_t release_index = 0U;
    for (const auto* release : eligible_releases(releases)) {
      const auto release_id = std::to_string(release->at("id").count());
      const auto& release_tag = release->at("tag_name").line();
      const auto release_url = optional_text(*release, "html_url");
      const auto published = published_at(*release);
      const auto& assets_url = release->at("assets_url").line();
      if (release_id.empty() || release_tag.empty() || assets_url.empty())
        throw std::runtime_error(repo + ": release metadata is incomplete");

      const std::string expected_assets_prefix =
          "https://api.github.com/repos/" + owner + "/" + repo + "/releases/";
      if (assets_url.rfind(expected_assets_prefix, 0U) != 0U ||
          assets_url.find_first_of("\r\n") != std::string::npos)
        throw std::runtime_error(repo + ": release assets URL is outside the expected GitHub repository");

      const fs::path assets_json =
          root / (".release-assets-" + repo + "-" + release_id + ".json");
      if (run("curl -fsSL --retry 5 " + github_headers() + " " +
              quote(assets_url + "?per_page=100") + " -o " +
              quote(assets_json.string()))) {
        fs::remove(json);
        fs::remove(assets_json);
        throw std::runtime_error("unable to read release assets for " + repo);
      }

      const auto assets = records::load(assets_json.string());
      fs::remove(assets_json);
      const auto* asset = single_asset(assets, deb_pattern);
      if (!asset) {
        if (release_index == 0U) {
          fs::remove(json);
          throw std::runtime_error(
              repo + ": latest eligible release does not contain exactly one matching DEB");
        }
        ++release_index;
        continue;
      }

      Package p;
      p.release_tag = release_tag;
      p.release_url = release_url;
      p.published = published;
      p.asset = asset->at("name").line();
      if (p.asset == "." || p.asset == ".." || p.asset.find_first_of("/\\") != std::string::npos)
        throw std::runtime_error(repo + ": invalid asset filename");
      const auto& url = asset->at("browser_download_url").line();
      p.sha = optional_text(*asset, "digest");
      const auto asset_id = asset_number(*asset);

      if (p.asset.empty() || url.empty() ||
          p.sha.rfind("sha256:", 0) != 0 || p.sha.size() != 71)
        throw std::runtime_error(repo + ": release asset metadata is incomplete");
      p.sha = p.sha.substr(7);
      p.version = package_version_from_identity(
          p.release_tag, p.asset, version_regex);
      if (!minimum_version.empty() &&
          run("dpkg --compare-versions " + quote(p.version) + " lt " +
              quote(minimum_version)) == 0) {
        ++release_index;
        continue;
      }

      const auto existing = std::find_if(
          packages.begin(), packages.end(),
          [&](const Package& item) { return item.version == p.version; });
      if (existing != packages.end()) {
        if (existing->sha != p.sha || existing->asset != p.asset)
          throw std::runtime_error(
              repo + ": package version " + p.version +
              " is reused by different release content");
        ++release_index;
        continue;
      }

      p.path = root / "public" / "pool" / "main" / p.asset;
      const auto mirror_url =
          "https://infiltrator-projects.github.io/Infiltrator-Repository/pool/main/" +
          url_encode_component(p.asset);
      bool materialized = false;
      // A missing pool entry is normal for a newly published version. Avoid
      // repeated CDN 404/504 responses consuming the entire Pages job timeout.
      if (!run("curl -fsSL --retry 0 --connect-timeout 6 --max-time 12 " +
               quote(mirror_url) + " -o " + quote(p.path.string()))) {
        if (digest(p.path) == p.sha) {
          materialized = true;
          std::cout << "Reused published mirror for " << p.asset << '\n';
        } else {
          fs::remove(p.path);
          std::cout << "Published mirror digest mismatch for " << p.asset
                    << "; falling back to GitHub release asset\n";
        }
      } else {
        fs::remove(p.path);
      }

      if (!materialized) {
        // An authenticated, bounded GitHub REST binary-asset request has
        // proven more reliable than the public CDN while it returns 504.
        // Prefer it for uncached packages; use the public browser endpoint
        // only as a fallback. All routes must pass the same SHA-256 and DEB
        // package identity validations below, with no partial-file reuse.
        const bool valid_asset_id =
            !asset_id.empty() && asset_id.size() <= 20 &&
            std::all_of(asset_id.begin(), asset_id.end(),
                        [](unsigned char c) { return c >= '0' && c <= '9'; });
        int download_status = 1;
        if (valid_asset_id) {
          const auto api_asset_url =
              "https://api.github.com/repos/" + owner + "/" + repo +
              "/releases/assets/" + asset_id;
          std::cout << "Using GitHub REST binary asset for " << p.asset
                    << '\n';
          download_status = run(
              "curl -fsSL --retry 2 --retry-delay 1 --connect-timeout 10 --max-time 60 " +
              github_asset_headers() + " " + quote(api_asset_url) +
              " -o " + quote(p.path.string()));
        }
        if (download_status) {
          fs::remove(p.path);
          std::cout << "REST asset unavailable; trying browser download for "
                    << p.asset << '\n';
          download_status = run(
              "curl -fsSL --retry 2 --retry-delay 1 --connect-timeout 10 --max-time 60 " +
              quote(url) + " -o " + quote(p.path.string()));
        }
        if (download_status) {
          fs::remove(p.path);
          throw std::runtime_error("unable to download " + p.asset +
                                   " from mirror, GitHub REST or browser asset");
        }
        // The third route has exactly the same digest and DEB identity gates
        // as the normal release-asset route. A JSON error body or stale file
        // cannot pass this check.
        if (digest(p.path) != p.sha) {
          fs::remove(p.path);
          throw std::runtime_error("SHA-256 mismatch for " + p.asset);
        }
      }

      check_deb_expected(
          p.path, p.version, expected_package_regex, expected_architecture);
      packages.push_back(std::move(p));
      ++release_index;
    }

    fs::remove(json);
    if (release_index == 0U)
      throw std::runtime_error(repo + ": no eligible releases found");
    if (packages.empty())
      throw std::runtime_error(repo + ": no usable packages found");

    std::sort(
        packages.begin(), packages.end(),
        [](const Package& a, const Package& b) {
          return newer(a.version, b.version);
        });
    return packages;
  }

static std::string publish_package_icon(const fs::path& root,
                                        const fs::path& public_dir,
                                        const std::string& id,
                                        const fs::path& package) {
  if (!std::regex_match(id, std::regex("^[A-Za-z0-9._-]+$")))
    throw std::runtime_error("unsafe catalogue id for icon publication: " + id);
  const fs::path staging = root / "build" / ("catalogue-icon-" + id);
  fs::remove_all(staging);
  fs::create_directories(staging);
  if (run("dpkg-deb -x " + quote(package.string()) + " " + quote(staging.string())))
    throw std::runtime_error("unable to extract icon from " + package.string());

  fs::path best;
  int best_kind = -1;
  std::uintmax_t best_size = 0;

  // Prefer the package-name alias explicitly provided for Mint Software
  // Manager.  Falling back to the largest icon in the package can select
  // status or helper artwork when an application ships several icons.
  const std::string package_name = deb_field(package, "Package");
  for (const std::string extension : {".svg", ".png", ".xpm"}) {
    const fs::path candidate =
        staging / "usr/share/app-install/icons" /
        (package_name + extension);
    if (!fs::is_regular_file(candidate)) continue;
    std::error_code ec;
    best = candidate;
    best_kind = 3;
    best_size = fs::file_size(candidate, ec);
    if (ec) best_size = 0;
    break;
  }

  for (const auto& entry : fs::recursive_directory_iterator(
           staging, fs::directory_options::skip_permission_denied)) {
    if (!entry.is_regular_file()) continue;
    const auto path = entry.path();
    const auto generic = path.generic_string();
    const auto ext = path.extension().string();
    const bool icon_tree = generic.find("/usr/share/icons/") != std::string::npos &&
                           generic.find("/apps/") != std::string::npos;
    const bool pixmap = generic.find("/usr/share/pixmaps/") != std::string::npos;
    if (!icon_tree && !pixmap) continue;
    const int kind = ext == ".svg" ? 2 : ext == ".png" ? 1 : ext == ".xpm" ? 0 : -1;
    if (kind < 0) continue;
    std::error_code ec;
    const auto size = fs::file_size(path, ec);
    const auto usable_size = ec ? std::uintmax_t{0} : size;
    if (kind > best_kind || (kind == best_kind && usable_size > best_size)) {
      best = path; best_kind = kind; best_size = usable_size;
    }
  }
  if (best.empty()) {
    fs::remove_all(staging);
    return {};
  }
  const auto icons = public_dir / "catalogue" / "icons";
  fs::create_directories(icons);
  const auto target = icons / (id + best.extension().string());
  fs::copy_file(best, target, fs::copy_options::overwrite_existing);
  fs::remove_all(staging);
  return "catalogue/icons/" + target.filename().string();
}


static std::string index_digest(const std::string& algorithm, const fs::path& file) {
  if (algorithm == "SHA256") return digest(file);
  if (algorithm != "SHA512") throw std::runtime_error("unsupported APT index hash");
  std::istringstream output(command_output("sha512sum " + quote(file.string())));
  std::string result;
  output >> result;
  if (!repository_indexes::valid_hash(algorithm, result))
    throw std::runtime_error("unable to hash APT index");
  return result;
}

static void retain_index_history(const fs::path& current, std::string previous_base, const fs::path& snapshot = {}) {
  const auto now = static_cast<std::int64_t>(std::time(nullptr));
  PrivateDirectory transfers("repository-index-history");
  repository_indexes::Loader load = [](const std::string&) -> std::optional<fs::path> {
    return std::nullopt;
  };
  std::size_t response = 0;
  if (!snapshot.empty()) {
    load = [&](const std::string& relative) -> std::optional<fs::path> {
      const auto file = snapshot / relative;
      if (!fs::is_regular_file(file)) return std::nullopt;
      return file;
    };
  } else if (!previous_base.empty()) {
    if (previous_base.rfind("https://", 0) != 0 ||
        previous_base.find_first_of("?#\r\n") != std::string::npos)
      throw std::runtime_error("previous repository must be an HTTPS base URL");
    while (previous_base.back() == '/') previous_base.pop_back();
    load = [&](const std::string& relative) -> std::optional<fs::path> {
      const auto destination = transfers.path() / ("response-" + std::to_string(response++));
      const auto url = previous_base + "/" + relative + "?index-history=" + std::to_string(now);
      const auto status = trim_eol(command_output(
          "curl --silent --show-error --location --proto '=https' --proto-redir '=https' "
          "--retry 2 --connect-timeout 15 --max-time 60 --max-filesize 16777216 --output " +
          quote(destination.string()) + " --write-out '%{http_code}' " + quote(url)));
      if (status == "404") return std::nullopt;
      if (status != "200")
        throw std::runtime_error("unable to retrieve previous APT index state: HTTP " + status);
      return destination;
    };
  }
  write(current / repository_indexes::manifest_path,
        repository_indexes::retain(current, load, index_digest, now));
}

// Desktop publication refreshes the viewer and four library records. Use the last
// successful, digest-checked Pages artifact only when it is still the live site.
// The workflow also checks the source diff before selecting this mode.
static bool desktop_package(const std::string& name) {
  return name == "image-viewer" || name == "intuition" || name == "gadtools" || name == "asl" || name == "graphics";
}

static std::string reuse_unchanged_pool(const fs::path& previous, const fs::path& current,
                                        size_t& package_count) {
  const auto index = fs::path("main/binary-amd64/Packages");
  const auto old = read(previous / "dists/beta" / index);
  if (old.empty() || old != read(previous / "dists/alpha" / index))
    throw std::runtime_error("previous package indexes do not agree");
  std::string kept;
  size_t pos = 0;
  while (pos < old.size()) {
    const auto stop = old.find("\n\n", pos);
    const auto block = old.substr(pos, stop == std::string::npos ? stop : stop - pos);
    pos = stop == std::string::npos ? old.size() : stop + 2;
    if (block.empty() || block == "\n") continue;
    auto field = [&](const std::string& key) {
      const auto record = "\n" + block + "\n";
      const auto search = "\n" + key + ": ";
      auto off = record.find(search);
      if (off == std::string::npos || record.find(search, off + 1) != std::string::npos)
        throw std::runtime_error("invalid " + key + " field in the deployed index");
      off += search.size();
      return record.substr(off, record.find('\n', off) - off);
    };
    if (desktop_package(field("Package"))) continue;
    const fs::path file(field("Filename"));
    if (file.parent_path() != "pool/main" || file.extension() != ".deb" ||
        !fs::is_regular_file(fs::symlink_status(previous / file)) ||
        std::to_string(fs::file_size(previous / file)) != field("Size"))
      throw std::runtime_error("snapshot and package index are inconsistent");
    fs::create_hard_link(previous / file, current / file);
    kept += block;
    if (kept.back() != '\n') kept += '\n';
    kept += '\n';
    ++package_count;
  }
  if (kept.empty()) throw std::runtime_error("previous package index has no other applications");
  return kept;
}

  static int publish(const fs::path& root, const std::string& previous_repository = {}, bool update = false) {
    const fs::path public_dir = root / "public";
    fs::remove_all(public_dir);
    fs::create_directories(public_dir / "pool" / "main");
    fs::create_directories(public_dir / "catalogue");
    fs::copy_file(root / "site" / "index.html", public_dir / "index.html");
    const auto calendar_preference = root / "site" / "infiltrator-calendar.pref";
    if (fs::exists(calendar_preference))
      fs::copy_file(calendar_preference, public_dir / "infiltrator-calendar.pref");
    write(public_dir / ".nojekyll", "");

    const auto source = records::load((root / "catalogue/apps-source.json").string());
    const auto snapshot = root / "build/previous";
    std::map<std::string, std::string> unchanged;
    if (update) {
      const auto prior = records::load((snapshot / "catalogue/apps.json").string());
      for (const auto& item : prior.array()) {
        const auto& key = item.at("id").line();
        if (!desktop_package(key) && !unchanged.emplace(key, records::encode(item)).second)
          throw std::runtime_error("duplicate application in the deployed catalogue");
      }
      for (const auto& dir : {"assets", "catalogue/icons"})
        if (fs::is_directory(snapshot / dir))
          fs::copy(snapshot / dir, public_dir / dir, fs::copy_options::recursive);
      for (const auto& file : {"native-installers.json", "native-installers-v2.json", "native-installers-v3.json"})
        fs::copy_file(snapshot / "catalogue" / file, public_dir / "catalogue" / file);
    }
    std::vector<std::string> catalogue_items;
    size_t package_version_count = 0;
    for (const auto& app : source.array()) {
      const auto& id = app.at("id").line();
      if (update && !desktop_package(id)) {
        const auto row = unchanged.find(id);
        if (row != unchanged.end()) {
          catalogue_items.push_back(std::move(row->second));
          unchanged.erase(row);
        } else if (!flag_set(app, "optional_until_release")) {
          throw std::runtime_error("missing application in the deployed snapshot: " + id);
        }
        continue;
      }
      const auto& name = app.at("name").line();
      const auto& repo = app.at("repo").line();
      const auto& category = app.at("category").line();
      const auto& description = app.at("description").text();
      const auto regex_text = optional_text(app, "deb_regex");
      const auto local_glob = optional_text(app, "local_deb_glob");
      const auto owner = optional_text(app, "owner", "Infiltrator-Projects");
      const auto version_regex = optional_text(app, "version_regex");
      const auto expected_package_regex = optional_text(app, "expected_package_regex");
      const auto expected_architecture = optional_text(app, "expected_architecture");
      const auto optional_until_release = flag_set(app, "optional_until_release");
      const auto minimum_version = optional_text(app, "minimum_version");
      if (expected_package_regex.empty() || expected_architecture.empty())
        throw std::runtime_error(name + ": expected package identity is not configured");
      std::vector<Package> packages;
      try {
        packages = local_glob.empty()
          ? remote_packages(root, owner, repo, regex_text, expected_package_regex, expected_architecture, version_regex, minimum_version)
          : local_packages(root, local_glob);
      } catch (const std::exception& error) {
        if (!optional_until_release) throw;
        std::cout << name << ": no eligible published package yet; catalogue entry remains pending ("
                  << error.what() << ")\n";
        continue;
      }
      if (!local_glob.empty())
        for (const auto& package : packages)
          check_deb_expected(package.path, package.version, expected_package_regex, expected_architecture);
      if (packages.empty()) throw std::runtime_error(name + ": no mirrored DEBs");
      for (auto& package : packages) {
        const auto target = public_dir / "pool" / "main" / package.asset;
        if (package.path != target) fs::copy_file(package.path, target, fs::copy_options::overwrite_existing);
        package.path = target; package.sha = digest(target);
      }
      if (packages.size() > 5) packages.resize(5);
      package_version_count += packages.size();
      std::ostringstream history;
      for (size_t i=0; i<packages.size(); ++i) {
        if (i) history << ',';
        history << metadata_json(packages[i], id, name, repo, owner, category, description);
      }
      auto latest = metadata_json(packages.front(), id, name, repo, owner, category, description);
      latest.pop_back();
      const auto icon_url = publish_package_icon(root, public_dir, id, packages.front().path);
      latest += ",\"icon\":\"" + json_escape(optional_text(app, "icon")) + "\"";
      if (!icon_url.empty()) {
        latest += ",\"icon_url\":\"" + json_escape(icon_url) + "\"";
        latest += ",\"icon_sha256\":\"" +
                  digest(public_dir / fs::path(icon_url)) + "\"";
      }
      latest += ",\"source_url\":\"https://github.com/" + json_escape(owner) + "/" + json_escape(repo) + "\",\"history\":[" + history.str() + "]}";
      catalogue_items.push_back(std::move(latest));
    }

    // Some products publish companion Debian packages that belong in APT but
    // should not appear as duplicate Software Centre application cards.  Each
    // supplemental package is independently release-discovered, digest-verified
    // and Debian-metadata-verified, then copied into the same multiversion pool.
    if (!unchanged.empty()) throw std::runtime_error("source and deployed catalogue entries differ");
    if (!update) for (const auto& app : source.array()) {
      auto extra = app.fields.find("supplemental_packages");
      if (extra == app.fields.end() || extra->second.type == Record::Null) continue;
      const auto& repo_name = app.at("repo").line();
      const auto owner = optional_text(app, "owner", "Infiltrator-Projects");
      for (const auto& item : extra->second.array()) {
        const auto& regex_text = item.at("deb_regex").line();
        const auto& expected_package_regex = item.at("expected_package_regex").line();
        const auto& expected_architecture = item.at("expected_architecture").line();
        const auto version_regex = optional_text(item, "version_regex");
        if (repo_name.empty() || regex_text.empty() || expected_package_regex.empty() ||
            expected_architecture.empty())
          throw std::runtime_error("supplemental package identity is incomplete");
        auto packages = remote_packages(root, owner, repo_name, regex_text,
                                        expected_package_regex, expected_architecture,
                                        version_regex);
        if (packages.size() > 5) packages.resize(5);
        for (auto& package : packages) {
          const auto target = public_dir / "pool" / "main" / package.asset;
          if (package.path != target)
            fs::copy_file(package.path, target, fs::copy_options::overwrite_existing);
          package.path = target;
          package.sha = digest(target);
        }
        package_version_count += packages.size();
      }
    }

    std::ostringstream apps; apps << "[\n";
    for (size_t i=0; i<catalogue_items.size(); ++i) apps << (i ? ",\n" : "") << "  " << catalogue_items[i];
    apps << "\n]\n";
    write(public_dir / "catalogue" / "apps.json", apps.str());

    // The staged pool contains only fresh packages until the previous index is merged.
    auto packages_text = command_output("cd " + quote(public_dir.string()) + " && dpkg-scanpackages --multiversion pool/main /dev/null");
    if (update) {
      packages_text = reuse_unchanged_pool(snapshot, public_dir, package_version_count) + packages_text;
      std::cout << "Reused unchanged package records from the last published repository\n";
    }
    for (const std::string suite : {"alpha", "beta"}) {
      const std::string suite_label = suite == "alpha" ? "Alpha" : "Beta";
      const auto binary = public_dir / "dists" / suite / "main" / "binary-amd64";
      fs::create_directories(binary);
      write(binary / "Packages", packages_text);
      if (run("gzip -9 -n -c " + quote((binary / "Packages").string()) + " > " + quote((binary / "Packages.gz").string())))
        throw std::runtime_error("gzip failed");
      const auto release = public_dir / "dists" / suite / "Release";
      const auto command = "cd " + quote(public_dir.string()) + " && apt-ftparchive "
        "-o APT::FTPArchive::Release::Origin=Infiltrator "
        "-o APT::FTPArchive::Release::Label='Infiltrator " + suite_label + "' "
        "-o APT::FTPArchive::Release::Suite=" + suite + " -o APT::FTPArchive::Release::Codename=" + suite +
        " -o APT::FTPArchive::Release::Architectures=amd64 -o APT::FTPArchive::Release::Components=main "
        "-o APT::FTPArchive::Release::Description='Software Repository " + suite + "' release dists/" + suite;
      auto release_text = command_output(command);
      const auto marker = "Codename: " + suite + "\n";
      const auto pos = release_text.find(marker);
      release_text.insert(pos == std::string::npos ? 0 : pos + marker.size(), "Acquire-By-Hash: yes\n");
      write(release, release_text);
    }
    bool signed_repo = false;
    const char* key = std::getenv("APT_SIGNING_KEY_B64");
    const char* fingerprint = std::getenv("APT_SIGNING_KEY_FINGERPRINT");
    if ((key && *key) || (fingerprint && *fingerprint)) {
      if (!key || !*key || !fingerprint || !*fingerprint) throw std::runtime_error("APT signing requires key and fingerprint");
      PrivateDirectory signing("repository-signing");
      const fs::path ghome = signing.path() / "gnupg";
      fs::create_directory(ghome, signing.path());
      const fs::path keyfile = signing.path() / "key.b64"; write(keyfile, key);
      if (run("base64 --decode " + quote(keyfile.string()) + " | GNUPGHOME=" + quote(ghome.string()) + " gpg --batch --import"))
        throw std::runtime_error("unable to import APT signing key");
      if (run("GNUPGHOME=" + quote(ghome.string()) + " gpg --batch --list-secret-keys " +
              quote(fingerprint) + " >/dev/null"))
        throw std::runtime_error("configured APT signing fingerprint was not found in imported secret key");
      const std::string pass = std::getenv("APT_SIGNING_PASSPHRASE") ? std::getenv("APT_SIGNING_PASSPHRASE") : "";
      const std::string common = "GNUPGHOME=" + quote(ghome.string()) + " gpg --batch --yes --pinentry-mode loopback " +
        (pass.empty() ? "" : "--passphrase \"$APT_SIGNING_PASSPHRASE\" ");
      for (const std::string suite : {"alpha", "beta"}) {
        const auto dir = public_dir / "dists" / suite;
        if (run(common + "--local-user " + quote(fingerprint) + " --clearsign --output " + quote((dir / "InRelease").string()) + " " + quote((dir / "Release").string())) ||
            run(common + "--local-user " + quote(fingerprint) + " --detach-sign --output " + quote((dir / "Release.gpg").string()) + " " + quote((dir / "Release").string())))
          throw std::runtime_error("repository signing failed");
      }
      if (run("GNUPGHOME=" + quote(ghome.string()) + " gpg --batch --export " + quote(fingerprint) + " > " + quote((public_dir / "repository-key.gpg").string())))
        throw std::runtime_error("unable to export repository key");
      signed_repo = true;
    }
    const auto generated_at = trim_eol(command_output("date -u +%Y-%m-%dT%H:%M:%SZ"));
    write(public_dir / "catalogue" / "repository.json",
          "{\"name\":\"Software\",\"suite\":\"beta\","
          "\"stable_reserved\":true,"
          "\"signed\":" + std::string(signed_repo ? "true" : "false") +
          ",\"history_limit\":5,\"app_count\":" +
          std::to_string(catalogue_items.size()) +
          ",\"package_version_count\":" + std::to_string(package_version_count) +
          ",\"generated_at\":\"" + json_escape(generated_at) + "\"}\n");
    retain_index_history(public_dir, previous_repository, update ? snapshot : fs::path{});
    std::cout << "Built " << catalogue_items.size() << " applications in " << public_dir << '\n';
    return 0;
  }
int main(int argc, char** argv) {
  try {
    if (argc == 5 && std::string(argv[1]) == "app-field") {
      const auto catalogue = records::load(argv[2]);
      const Record* result = nullptr;
      for (const auto& row : catalogue.array()) {
        if (row.at("id").line() != argv[3]) continue;
        if (result) throw std::runtime_error("Duplicate application id");
        result = &row;
      }
      if (!result) throw std::runtime_error("Application not found");
      std::cout << result->at(argv[4]).line() << '\n';
      return 0;
    }
    if (argc == 3 && std::string(argv[1]) == "package-names") {
      const auto catalogue = records::load(argv[2]);
      records::require(!catalogue.array().empty(), "Empty catalogue");
      for (const auto& row : catalogue.array()) std::cout << row.at("package").line() << '\n';
      return 0;
    }
    if (argc == 3 && std::string(argv[1]) == "release-count") {
      const auto snapshot = records::load(argv[2]);
      const auto& releases = snapshot.at("releases");
      records::require(releases.type == Record::Object, "Invalid release map");
      std::cout << releases.fields.size() << '\n';
      return 0;
    }
    if (argc >= 2 && std::string(argv[1]) == "validate-deb") {
      if (argc != 6 && argc != 8) {
        std::cerr << "usage: repository-tool validate-deb FILE RELEASE_TAG PACKAGE_REGEX ARCHITECTURE [ASSET VERSION_REGEX]\n";
        return 2;
      }
      const auto version = argc == 8
        ? package_version_from_identity(argv[3], argv[6], argv[7])
        : release_version(argv[3]);
      check_deb_expected(fs::path(argv[2]), version, argv[4], argv[5]);
      return 0;
    }
    std::string previous_repository;
    if (argc == 4 && std::string(argv[1]) == "publish" && std::string(argv[2]) == "--previous-url")
      previous_repository = argv[3];
    else if (argc != 2) { std::cerr << "usage: repository-tool <materialize|sync-intune|publish [--previous-url HTTPS_URL]|publish-desktop|validate-deb|app-field FILE ID FIELD|package-names FILE|release-count FILE>\n"; return 2; }
    fs::path root;
    if (const char* configured = std::getenv("REPOSITORY_ROOT"); configured && *configured) {
      root = fs::absolute(configured);
    } else {
      root = fs::current_path();
      if (!fs::exists(root / "catalogue"))
        root = fs::absolute(fs::path(argv[0])).parent_path().parent_path();
    }
    const std::string command = argv[1];
    if (command == "materialize") return materialize(root);
    if (command == "sync-intune") return sync_intune(root);
    if (command == "publish-desktop") return publish(root, {}, true);
    if (command == "publish") return publish(root, previous_repository);
    throw std::runtime_error("unknown command: " + command);
  } catch (const std::exception& error) {
    std::cerr << "repository-tool: " << error.what() << '\n';
    return 1;
  }
}
