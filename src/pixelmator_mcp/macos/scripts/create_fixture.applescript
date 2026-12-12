use AppleScript version "2.4"
use scripting additions

using terms from application id "com.pixelmatorteam.pixelmator.x"
on run argv
	set appPath to item 1 of argv
	set outputPath to item 2 of argv
	set appLocation to (POSIX file appPath) as alias
	set outputFile to POSIX file outputPath
	set targetDocument to missing value

	tell application appLocation
		try
			set targetDocument to make new document with properties {width:1600, height:900, resolution:72}
			tell targetDocument
				set cardGroup to make new group layer at beginning of layers with properties {name:"Card"}
				tell cardGroup
					make new text layer at beginning of layers with properties {name:"Headline", text content:"Fixture headline"}
				end tell
			end tell
			save targetDocument in outputFile
			close targetDocument saving no
			return "OK"
		on error errorMessage number errorNumber
			if targetDocument is not missing value then
				try
					close targetDocument saving no
				end try
			end if
			error errorMessage number errorNumber
		end try
	end tell
end run
end using terms from
