// SPDX-License-Identifier: MIT
// Phone numbers for the service (platform.h), with libphonenumber as Calls and Chatty use it
// through evolution-data-server: national numbers are read in the region of the person's locale.
#include "platform.h"

#include <phonenumbers/phonenumberutil.h>
#include <phonenumbers/shortnumberinfo.h>

#include <glib.h>

namespace securecall {

namespace {

using i18n::phonenumbers::PhoneNumber;
using i18n::phonenumbers::PhoneNumberUtil;
using i18n::phonenumbers::ShortNumberInfo;

// "de_DE.UTF-8" → "DE"; the first of the locale variables that names a country
std::string region()
{
    for (const char* var : {"LC_ALL", "LC_TELEPHONE", "LC_ADDRESS", "LANG"}) {
        const char* v = g_getenv(var);
        if (!v)
            continue;
        std::string s = v;
        auto u = s.find('_');
        if (u != std::string::npos && s.size() >= u + 3 && g_ascii_isalpha(s[u + 1])
            && g_ascii_isalpha(s[u + 2]))
            return {char(g_ascii_toupper(s[u + 1])), char(g_ascii_toupper(s[u + 2]))};
    }
    return "ZZ";
}

class PhoneNumbers final : public Numbers {
public:
    PhoneNumbers() : util_(*PhoneNumberUtil::GetInstance()), region_(region()) {}

    std::string normalize(const std::string& number) override
    {
        PhoneNumber pn;
        if (special(number) || util_.Parse(number, region_, &pn) != PhoneNumberUtil::NO_PARSING_ERROR
            || !util_.IsValidNumber(pn))
            return number;
        std::string out;
        util_.Format(pn, PhoneNumberUtil::E164, &out);
        return out;
    }

    NumberKind kind(const std::string& number) override
    {
        PhoneNumber pn;
        if (special(number) || util_.Parse(number, region_, &pn) != PhoneNumberUtil::NO_PARSING_ERROR
            || !util_.IsValidNumber(pn))
            return NumberKind::Special;
        switch (util_.GetNumberType(pn)) {
        case PhoneNumberUtil::MOBILE:
        // North America does not tell mobile from landline numbers; a landline there drops a
        // binary SMS
        case PhoneNumberUtil::FIXED_LINE_OR_MOBILE:
            return NumberKind::Mobile;
        case PhoneNumberUtil::FIXED_LINE:
        case PhoneNumberUtil::VOIP:
            return NumberKind::Fixed;
        default:
            return NumberKind::Special;
        }
    }

private:
    // Emergency and short numbers of the region: never an SMS, never rewritten
    bool special(const std::string& number)
    {
        if (short_.IsEmergencyNumber(number, region_))
            return true;
        PhoneNumber pn;
        return util_.Parse(number, region_, &pn) == PhoneNumberUtil::NO_PARSING_ERROR
               && short_.IsPossibleShortNumberForRegion(pn, region_)
               && !util_.IsValidNumber(pn);
    }

    const PhoneNumberUtil& util_;
    ShortNumberInfo short_;
    std::string region_;
};

} // namespace

std::unique_ptr<Numbers> make_numbers() { return std::make_unique<PhoneNumbers>(); }

} // namespace securecall
